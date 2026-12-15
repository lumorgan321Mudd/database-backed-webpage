import os
import sys
import json
import zipfile
from pathlib import Path

import psycopg2
from psycopg2.extras import execute_values


BATCH_SIZE = 1000


def remove_nulls(s):
    if s is None:
        return None
    return s.replace('\x00', '')


def insert_batch(conn, batch):
    users = []
    tweets = []

    for tweet in batch:
        user = tweet['user']

        users.append((
            user['id'],
            remove_nulls(user['screen_name']),
            remove_nulls(user['name']),
            user['created_at']
        ))

        text = tweet.get('extended_tweet', {}).get(
            'full_text', tweet.get('text')
        )

        tweets.append((
            tweet['id'],
            user['id'],
            remove_nulls(text),
            tweet['created_at']
        ))

    with conn:
        with conn.cursor() as cur:
            execute_values(cur, """
                INSERT INTO users
                    (id_users, screen_name, name, created_at)
                VALUES %s
                ON CONFLICT DO NOTHING
            """, users)

            cur.execute("""
                SELECT id_users
                FROM users
                WHERE id_users = ANY(%s)
            """, ([user[0] for user in users],))

            existing_ids = {row[0] for row in cur.fetchall()}

            # Handle historical username conflicts.
            missing_users = [
                (u[0], f'imported:{u[0]}', u[2], u[3])
                for u in users
                if u[0] not in existing_ids
            ]

            if missing_users:
                execute_values(cur, """
                    INSERT INTO users
                        (id_users, screen_name, name, created_at)
                    VALUES %s
                    ON CONFLICT DO NOTHING
                """, missing_users)

            execute_values(cur, """
                INSERT INTO tweets
                    (id_tweets, id_users, text, created_at)
                VALUES %s
                ON CONFLICT DO NOTHING
            """, tweets)


def normalize_tweet(record):
    if record.get('user'):
        return record

    data = record.get('data', {})
    users = record.get('includes', {}).get('users', [])

    author_id = data.get('author_id')

    for user in users:
        if user['id'] == author_id:
            return {
                'id': int(data['id']),
                'text': data['text'],
                'created_at': data['created_at'],
                'user': {
                    'id': int(user['id']),
                    'screen_name': user['username'],
                    'name': user.get('name'),
                    'created_at': user['created_at']
                }
            }

    return None


def load_file(conn, filename, max_tweets=None):
    print(f'Loading {filename}', flush=True)

    batch = []
    count = 0

    with zipfile.ZipFile(filename) as archive:
        for name in archive.namelist():
            if name.endswith('/'):
                continue

            with archive.open(name) as file:
                for line in file:
                    tweet = normalize_tweet(json.loads(line))

                    if tweet is None:
                        continue

                    batch.append(tweet)
                    count += 1

                    if len(batch) >= BATCH_SIZE:
                        insert_batch(conn, batch)
                        batch = []

                    if max_tweets is not None and count >= max_tweets:
                        if batch:
                            insert_batch(conn, batch)

                        print(f'Processed {count} tweets', flush=True)
                        return

    if batch:
        insert_batch(conn, batch)

    print(f'Processed {count} tweets', flush=True)


def get_row_counts(conn):
    with conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT
                    (SELECT COUNT(*) FROM users),
                    (SELECT COUNT(*) FROM tweets)
            """)

            return cur.fetchone()


def main():
    url = os.environ['DATABASE_URL'].replace(
        'postgresql+psycopg2://', 'postgresql://', 1
    )

    conn = psycopg2.connect(url)

    target = 1_000_000
    max_tweets = 200_000

    user_count, tweet_count = get_row_counts(conn)

    for filename in sorted(Path(sys.argv[1]).glob('*.zip'),
                           reverse=True):

        if user_count >= target and tweet_count >= target:
            break

        load_file(conn, filename, max_tweets)

        user_count, tweet_count = get_row_counts(conn)

        print(f'Users: {user_count:,} / {target:,}', flush=True)
        print(f'Tweets: {tweet_count:,} / {target:,}', flush=True)

    with conn:
        with conn.cursor() as cur:
            for table, column in [
                ('users', 'id_users'),
                ('tweets', 'id_tweets')
            ]:
                cur.execute(f"""
                    SELECT setval(
                        pg_get_serial_sequence('{table}', '{column}'),
                        COALESCE(MAX({column}), 1),
                        MAX({column}) IS NOT NULL
                    )
                    FROM {table}
                """)

            print('Building spelling vocabulary...', flush=True)

            cur.execute("""
                INSERT INTO fts_word (word)
                SELECT word
                FROM ts_stat(
                    'SELECT to_tsvector(''simple'', text) FROM tweets'
                )
                ON CONFLICT (word) DO NOTHING
            """)

            cur.execute("ANALYZE users")
            cur.execute("ANALYZE tweets")
            cur.execute("ANALYZE fts_word")

            cur.execute("SELECT COUNT(*) FROM fts_word")
            print(f'Vocabulary size: {cur.fetchone()[0]}', flush=True)

    print(f'Final users: {user_count:,}', flush=True)
    print(f'Final tweets: {tweet_count:,}', flush=True)

    if user_count >= target and tweet_count >= target:
        print('Both tables meet the row requirement!', flush=True)
    else:
        print('Minimum row requirement not yet met.', flush=True)

    conn.close()


if __name__ == '__main__':
    main()
