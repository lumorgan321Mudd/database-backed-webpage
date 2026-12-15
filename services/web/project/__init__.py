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
