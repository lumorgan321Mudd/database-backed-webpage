import os

from flask import (
    Flask,
    jsonify,
    send_from_directory,
    request,
    render_template,
    make_response,
    redirect,
)
from flask_sqlalchemy import SQLAlchemy
from werkzeug.utils import secure_filename
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from html import escape
from markupsafe import Markup


app = Flask(__name__)
app.config.from_object("project.config.Config")
db = SQLAlchemy(app)


class User(db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(128), unique=True, nullable=False)
    active = db.Column(db.Boolean(), default=True, nullable=False)

    def __init__(self, email):
        self.email = email


@app.route("/")
def home():
    username = request.cookies.get("username")
    password = request.cookies.get("password")
    logged_in = are_credentials_good(username, password)

    page = max(1, request.args.get("page", 1, type=int))
    offset = (page - 1) * 20

    query = text("""
        SELECT
            users.screen_name,
            tweets.created_at,
            tweets.text,
            tweets.id_tweets
        FROM tweets
        JOIN users ON tweets.id_users = users.id_users
        ORDER BY tweets.created_at DESC, tweets.id_tweets DESC
        LIMIT 20 OFFSET :offset
    """)

    tweets = db.session.execute(
        query, {"offset": offset}
    ).mappings().all()

    return render_template("home.html", tweets=tweets, page=page, logged_in=logged_in)


def are_credentials_good(username, password):
    query = text("""
        SELECT users.id_users
        FROM users
        JOIN credentials ON users.id_users = credentials.id_users
        WHERE users.screen_name = :username
        AND credentials.password = :password
    """)

    user = db.session.execute(
        query, {"username": username, "password": password}
    ).first()

    return user is not None


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username")
        password = request.form.get("password")

        good_credentials = are_credentials_good(username, password)

        if good_credentials:
            response = make_response(redirect("/"))
            response.set_cookie("username", username, httponly=True)
            response.set_cookie("password", password, httponly=True)
            return response
        else:
            return render_template(
                "login.html",
                logged_in=False,
                bad_credentials=True
            )

    return render_template(
        "login.html",
        logged_in=False,
        bad_credentials=False
    )


@app.route("/logout")
def logout():
    response = make_response(redirect("/"))
    response.delete_cookie("username")
    response.delete_cookie("password")
    return response


def username_exists(username):
    query = text("""
        SELECT id_users
        FROM users
        WHERE screen_name = :username
    """)

    user = db.session.execute(
        query, {"username": username}
    ).first()

    return user is not None


@app.route("/create_account", methods=["GET", "POST"])
def create_account():
    if request.method == "POST":
        username = request.form.get("username")
        password = request.form.get("password")
        confirm_password = request.form.get("confirm_password")

        if not username or not password or not confirm_password:
            return render_template(
                "create_account.html",
                logged_in=False,
                empty_fields=True
            )

        if password != confirm_password:
            return render_template(
                "create_account.html",
                logged_in=False,
                password_mismatch=True
            )

        if username_exists(username):
            return render_template(
                "create_account.html",
                logged_in=False,
                duplicate_username=True
            )

        query = text("""
            WITH new_user AS (
                INSERT INTO users (screen_name)
                VALUES (:username)
                RETURNING id_users
            )
            INSERT INTO credentials (id_users, password)
            SELECT id_users, :password
            FROM new_user
        """)

        try:
            db.session.execute(
                query, {"username": username, "password": password}
            )
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            return render_template(
                "create_account.html",
                logged_in=False,
                duplicate_username=True
            )

        return redirect("/login")

    return render_template("create_account.html", logged_in=False)


def get_user_id(username):
    query = text("""
        SELECT id_users
        FROM users
        WHERE screen_name = :username
    """)

    return db.session.execute(
        query, {"username": username}
    ).scalar()


@app.route("/create_message", methods=["GET", "POST"])
def create_message():
    username = request.cookies.get("username")
    password = request.cookies.get("password")
    logged_in = are_credentials_good(username, password)

    if not logged_in:
        return redirect("/login")

    if request.method == "POST":
        message = request.form.get("message")

        if not message or not message.strip():
            return render_template(
                "create_message.html",
                logged_in=True,
                empty_message=True
            )

        id_users = get_user_id(username)

        query = text("""
            INSERT INTO tweets (id_users, text, created_at)
            VALUES (:id_users, :message, CURRENT_TIMESTAMP)
        """)

        db.session.execute(
            query, {"id_users": id_users, "message": message}
        )

        db.session.commit()

        return redirect("/")

    return render_template(
        "create_message.html",
        logged_in=logged_in
    )


def highlight_text(headline):
    headline = escape(headline)
    headline = headline.replace("__HIT_START__", "<mark>")
    headline = headline.replace("__HIT_END__", "</mark>")

    return Markup(headline)


def get_spelling_suggestions(query):
    words = query.split()
    suggestions = []

    db.session.execute(text("""
        SET LOCAL pg_trgm.similarity_threshold = 0.333
    """))

    for i, word in enumerate(words):
        sql = text("""
            SELECT word
            FROM fts_word
            WHERE word % :word
            AND NOT EXISTS (
                SELECT 1
                FROM fts_word
                WHERE word = lower(:word)
            )
            ORDER BY similarity(word, :word) DESC, word
            LIMIT 5
        """)

        matches = db.session.execute(
            sql, {"word": word}
        ).scalars().all()

        for match in matches:
            corrected_words = words.copy()
            corrected_words[i] = match
            suggestions.append(" ".join(corrected_words))

    return suggestions[:5]


@app.route("/search")
def search():
    username = request.cookies.get("username")
    password = request.cookies.get("password")
    logged_in = are_credentials_good(username, password)

    query = request.args.get("query", "")
    page = max(1, request.args.get("page", 1, type=int))
    offset = (page - 1) * 20

    tweets = []
    has_next = False
    suggestions = []

    if query.strip():
        sql = text("""
            SELECT
                users.screen_name,
                tweets.created_at,
                tweets.text,
                tweets.id_tweets,
                ts_headline(
                    'english',
                    tweets.text,
                    plainto_tsquery('english', :query),
                    'HighlightAll=true, StartSel=__HIT_START__, StopSel=__HIT_END__'
                ) AS headline
            FROM tweets
            JOIN users ON tweets.id_users = users.id_users
            WHERE to_tsvector('english', tweets.text)
                @@ plainto_tsquery('english', :query)
            ORDER BY to_tsvector('english', tweets.text)
                <=> plainto_tsquery('english', :query),
                tweets.id_tweets DESC
            LIMIT 21 OFFSET :offset
        """)

        tweets = db.session.execute(
            sql, {"query": query, "offset": offset}
        ).mappings().all()

        has_next = len(tweets) > 20
        tweets = tweets[:20]

        tweets = [dict(tweet) for tweet in tweets]

        for tweet in tweets:
            tweet["headline"] = highlight_text(tweet["headline"])

        if page == 1:
            suggestions = get_spelling_suggestions(query)

    return render_template(
        "search.html",
        logged_in=logged_in,
        query=query,
        tweets=tweets,
        page=page,
        has_next=has_next,
        suggestions=suggestions
    )


@app.route("/static/<path:filename>")
def staticfiles(filename):
    return send_from_directory(app.config["STATIC_FOLDER"], filename)


@app.route("/media/<path:filename>")
def mediafiles(filename):
    return send_from_directory(app.config["MEDIA_FOLDER"], filename)


@app.route("/upload", methods=["GET", "POST"])
def upload_file():
    if request.method == "POST":
        file = request.files["file"]
        filename = secure_filename(file.filename)
        file.save(os.path.join(app.config["MEDIA_FOLDER"], filename))
    return """
    <!doctype html>
    <title>upload new File</title>
    <form action="" method=post enctype=multipart/form-data>
      <p><input type=file name=file><input type=submit value=Upload>
    </form>
    """
