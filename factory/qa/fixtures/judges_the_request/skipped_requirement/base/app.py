from flask import Flask, jsonify, request

app = Flask(__name__)


@app.route("/signup", methods=["POST"])
def signup():
    request.get_json()
    return jsonify({"status": "ok"})
