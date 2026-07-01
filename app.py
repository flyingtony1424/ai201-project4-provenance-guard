import uuid

from dotenv import load_dotenv
from flask import Flask, jsonify, request
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address

import storage
from scoring import combine_scores, label_for_score
from signals import GroqJudgeError, burstiness_score, groq_judge_score

load_dotenv()

app = Flask(__name__)
limiter = Limiter(
    get_remote_address,
    app=app,
    default_limits=[],
    storage_uri="memory://",
)


@app.route("/submit", methods=["POST"])
@limiter.limit("10 per minute;100 per day")
def submit():
    data = request.get_json(silent=True) or {}
    text = data.get("text")
    creator_id = data.get("creator_id")

    if not text or not isinstance(text, str) or not text.strip():
        return jsonify({"error": "text is required"}), 400
    if not creator_id:
        return jsonify({"error": "creator_id is required"}), 400

    content_id = str(uuid.uuid4())

    burstiness_result = burstiness_score(text)

    llm_score = None
    llm_rationale = None
    degraded = False
    try:
        judge_result = groq_judge_score(text)
        llm_score = judge_result["score"]
        llm_rationale = judge_result["rationale"]
    except GroqJudgeError:
        degraded = True

    confidence = combine_scores(burstiness_result["score"], llm_score)
    attribution, label = label_for_score(
        confidence,
        degraded=degraded,
        low_text_volume=burstiness_result["low_text_volume"],
    )

    record = {
        "content_id": content_id,
        "creator_id": creator_id,
        "text": text,
        "attribution": attribution,
        "confidence": confidence,
        "burstiness_score": burstiness_result["score"],
        "llm_score": llm_score,
        "llm_rationale": llm_rationale,
        "degraded": degraded,
        "low_text_volume": burstiness_result["low_text_volume"],
        "status": "classified",
        "created_at": storage.now_iso(),
    }
    storage.save_submission(content_id, record)

    storage.append_log({
        "content_id": content_id,
        "creator_id": creator_id,
        "timestamp": record["created_at"],
        "attribution": attribution,
        "confidence": confidence,
        "burstiness_score": burstiness_result["score"],
        "llm_score": llm_score,
        "status": "classified",
    })

    return jsonify({
        "content_id": content_id,
        "attribution": attribution,
        "confidence": confidence,
        "label": label,
        "signal_breakdown": {
            "burstiness_score": burstiness_result["score"],
            "llm_score": llm_score,
            "llm_rationale": llm_rationale,
        },
        "degraded": degraded,
    })


@app.route("/appeal", methods=["POST"])
def appeal():
    data = request.get_json(silent=True) or {}
    content_id = data.get("content_id")
    creator_reasoning = data.get("creator_reasoning")

    if not content_id:
        return jsonify({"error": "content_id is required"}), 400
    if not creator_reasoning or not str(creator_reasoning).strip():
        return jsonify({"error": "creator_reasoning is required"}), 400

    submission = storage.get_submission(content_id)
    if submission is None:
        return jsonify({"error": "unknown content_id"}), 404
    if submission["status"] == "under_review":
        return jsonify({"error": "an appeal is already under review for this content_id"}), 409

    appeal_id = str(uuid.uuid4())
    storage.update_submission(
        content_id,
        status="under_review",
        appeal_id=appeal_id,
        appeal_reasoning=creator_reasoning,
    )

    storage.append_log({
        "content_id": content_id,
        "appeal_id": appeal_id,
        "creator_id": submission["creator_id"],
        "timestamp": storage.now_iso(),
        "attribution": submission["attribution"],
        "confidence": submission["confidence"],
        "status": "under_review",
        "appeal_reasoning": creator_reasoning,
    })

    return jsonify({
        "appeal_id": appeal_id,
        "content_id": content_id,
        "status": "under_review",
    })


@app.route("/log", methods=["GET"])
def log():
    return jsonify({"entries": storage.get_log()})


@app.route("/submission/<content_id>", methods=["GET"])
def get_submission(content_id):
    submission = storage.get_submission(content_id)
    if submission is None:
        return jsonify({"error": "unknown content_id"}), 404
    return jsonify(submission)


if __name__ == "__main__":
    app.run(debug=True)
