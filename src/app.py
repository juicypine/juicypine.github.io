"""AI Usage Monitor - 로컬 학습용 최소 웹 애플리케이션."""
import os
import secrets
from decimal import Decimal, InvalidOperation
from functools import wraps

from dotenv import load_dotenv
from flask import (Flask, abort, flash, redirect, render_template, request,
                   session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash
from uuid import uuid4
from hub_service import send_hub_message, HubSetupError, model_name

from db import connect, ensure_monthly_budget, this_month
from usage_service import record_usage
from reporting import get_history, get_statistics
from admin_service import (get_admin_data, create_service, create_model,
                           toggle_model, change_pricing)

load_dotenv()
if not os.getenv("SECRET_KEY") or os.getenv("SECRET_KEY") == "REPLACE_WITH_RANDOM_64_HEX_CHARACTERS":
    raise RuntimeError(".env의 SECRET_KEY를 무작위 문자열로 설정하세요.")

app = Flask(__name__)
app.secret_key = os.environ["SECRET_KEY"]
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if "user_id" not in session:
            return redirect(url_for("login"))
        return fn(*args, **kwargs)
    return wrapper


def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if "user_id" not in session:
            return redirect(url_for("login"))
        # 세션이 아니라 DB의 현재 권한을 확인하여 권한 변경도 즉시 반영
        with connect() as conn:
            row = conn.execute("SELECT user_role FROM app_users WHERE user_id = %s",
                               (session["user_id"],)).fetchone()
        if row is None or row["user_role"] != "ADMIN":
            abort(403, "관리자만 접근할 수 있습니다.")
        return fn(*args, **kwargs)
    return wrapper


@app.before_request
def csrf_protect():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_hex(24)
    if request.method == "POST":
        posted = request.form.get("csrf_token", "")
        if not secrets.compare_digest(posted, session["csrf_token"]):
            abort(400, "유효하지 않은 요청입니다. 페이지를 새로고침하세요.")


@app.get("/")
def home():
    return redirect(url_for("dashboard" if "user_id" in session else "login"))


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        if "@" not in email or not email or len(email) > 255 or len(password) < 8:
            flash("유효한 이메일과 8자 이상의 비밀번호를 입력하세요.", "error")
        else:
            with connect() as conn:
                found = conn.execute("SELECT 1 FROM app_users WHERE email = %s", (email,)).fetchone()
                if found:
                    flash("이미 등록된 이메일입니다.", "error")
                else:
                    # 경쟁 가입 요청까지 처리하려면 UNIQUE 제약조건이 최종 방어선이 된다.
                    with conn.transaction():
                        row = conn.execute(
                            """INSERT INTO app_users(email, password_hash)
                               VALUES (%s, %s) ON CONFLICT (email) DO NOTHING
                               RETURNING user_id""",
                            (email, generate_password_hash(password)),
                        ).fetchone()
                        if row:
                            ensure_monthly_budget(conn, row["user_id"])
                    if row:
                        flash("계정이 생성되었습니다. 로그인하세요.", "success")
                        return redirect(url_for("login"))
                    flash("이미 등록된 이메일입니다.", "error")
    return render_template("auth.html", mode="register")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        with connect() as conn:
            user = conn.execute("SELECT * FROM app_users WHERE email = %s", (email,)).fetchone()
        if user and check_password_hash(user["password_hash"], password):
            session.clear()
            session["user_id"] = user["user_id"]
            session["email"] = user["email"]
            session["user_role"] = user["user_role"]
            session["csrf_token"] = secrets.token_hex(24)
            return redirect(url_for("dashboard"))
        flash("이메일 또는 비밀번호가 올바르지 않습니다.", "error")
    return render_template("auth.html", mode="login")


@app.post("/logout")
@login_required
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.get("/dashboard")
@login_required
def dashboard():
    with connect() as conn:
        ensure_monthly_budget(conn, session["user_id"])
        budget = conn.execute(
            """SELECT * FROM monthly_budgets
               WHERE user_id = %s AND budget_month = %s""",
            (session["user_id"], this_month()),
        ).fetchone()
        models = conn.execute(
            """SELECT m.model_id, s.service_name, m.model_name,
                      p.input_per_1m, p.output_per_1m
               FROM ai_models m JOIN ai_services s ON m.service_id = s.service_id
               JOIN model_pricing p ON p.model_id = m.model_id AND p.valid_to IS NULL
               WHERE m.is_active = TRUE ORDER BY s.service_name, m.model_name"""
        ).fetchall()
        recent = conn.execute(
            """SELECT r.used_at, s.service_name, m.model_name,
                      r.input_tokens, r.output_tokens, r.cost_usd
               FROM usage_records r JOIN ai_models m ON r.model_id = m.model_id
               JOIN ai_services s ON s.service_id = m.service_id
               WHERE r.user_id = %s ORDER BY r.used_at DESC LIMIT 10""",
            (session["user_id"],),
        ).fetchall()
        summary = conn.execute(
            """SELECT s.service_name, COUNT(*) AS use_count,
                      SUM(r.input_tokens + r.output_tokens) AS total_tokens,
                      SUM(r.cost_usd) AS total_cost
               FROM usage_records r
               JOIN ai_models m ON m.model_id = r.model_id
               JOIN ai_services s ON s.service_id = m.service_id
               WHERE r.user_id = %s
               GROUP BY s.service_name ORDER BY total_cost DESC""",
            (session["user_id"],),
        ).fetchall()
    return render_template("dashboard.html", budget=budget, models=models,
                           recent=recent, summary=summary)


@app.get("/history")
@login_required
def history():
    try:
        data = get_history(session["user_id"], request.args)
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("history"))
    return render_template("history.html", **data)


@app.get("/statistics")
@login_required
def statistics():
    data = get_statistics(session["user_id"])
    return render_template("statistics.html", **data)


@app.post("/record")
@login_required
def record():
    try:
        model_id = int(request.form.get("model_id", "0"))
        input_tokens = int(request.form.get("input_tokens", "-1"))
        output_tokens = int(request.form.get("output_tokens", "-1"))
        # 모의 AI 호출: 실제 외부 서비스에 요청을 보내지 않음.
        result = record_usage(session["user_id"], model_id, input_tokens, output_tokens)
        if result["status"] == "SUCCESS":
            flash(f"기록 저장 완료! 계산 비용: ${result['cost_usd']}", "success")
        else:
            flash("이번 달 예산 또는 API 호출 한도를 초과했습니다.", "error")
    except (ValueError, InvalidOperation) as e:
        flash(f"입력 오류: {e}", "error")
    return redirect(url_for("dashboard"))


@app.route("/hub-chat", methods=["GET", "POST"])
@login_required
def hub_chat():
    """브라우저 폼의 request_id로 새로고침/동시 중복 제출을 서버에서 방지."""
    question = ""
    result = None
    if request.method == "POST":
        question = request.form.get("question", "")
        try:
            # UI의 고정 요청 UUID를 그대로 전달: 재전송은 Hub API를 다시 호출하지 않음.
            result = send_hub_message(session["user_id"], question,
                                      request_id=request.form.get("request_id", ""))
            status = result["status"]
            if status == "SUCCESS":
                flash("실제 토큰 사용량을 기록하고 예약을 정산했습니다.", "success")
            elif status == "DENIED":
                flash("호출 전 월별 한도 검사에서 거부했습니다. Hub API는 호출되지 않았습니다.", "error")
            elif status == "REPLAY":
                flash(f"이미 접수된 요청입니다 ({result.get('original_status')}). "
                      "Hub API를 다시 호출하지 않았습니다. 새 질문은 페이지를 새로고침하세요.", "error")
            elif status == "API_REJECTED":
                flash("Hub가 요청을 거부하여 예약을 해제했습니다. "
                      "개발키·모델·허용량을 확인하세요." +
                      (f" (HTTP {result['http_status']})" if result.get("http_status") else ""), "error")
            elif status == "UNKNOWN":
                flash("네트워크/서버 오류로 Hub 처리 여부가 불명확합니다. "
                      "예약을 유지했습니다. 동일 요청을 재호출하지 말고 복구 목록을 확인하세요.", "error")
            elif status == "MISSING_USAGE":
                flash("Hub 응답에 유효한 토큰 사용량이 없어 예약을 유지했습니다. "
                      "재호출하지 말고 복구 목록을 확인하세요.", "error")
            elif status == "OVER_BUDGET":
                flash("실제 추정 비용이 잔여 예산을 초과했습니다. API 토큰 내역을 별도 보존했습니다. "
                      "예산을 늘리고 재정산하세요. API 재호출은 하지 마세요.", "error")
            else:
                flash(f"Hub 요청 상태: {status}", "error")
        except (ValueError, HubSetupError) as exc:
            flash(str(exc), "error")
        except Exception:
            app.logger.exception("Hub 사용량 기록/정산 오류")
            flash("DB 기록 단계에서 오류가 발생했습니다. API는 이미 처리되었을 수 있습니다. "
                  "즉시 재시도하지 말고 python reconcile_hub.py --list 로 상태를 확인하세요.", "error")
    return render_template("hub_chat.html", question=question,
                           result=result, hub_model=model_name(),
                           next_request_id=str(uuid4()))


@app.post("/budget")
@login_required
def update_budget():
    try:
        budget_limit = Decimal(request.form.get("budget_limit", "")).quantize(Decimal("0.000001"))
        call_limit = int(request.form.get("call_limit", ""))
        if budget_limit < 0 or call_limit < 0:
            raise ValueError("음수 한도는 허용되지 않습니다.")
        with connect() as conn:
            updated = conn.execute(
                """UPDATE monthly_budgets
                   SET budget_limit = %s, call_limit = %s
                   WHERE user_id = %s AND budget_month = %s
                     AND spent_amount + hub_reserved_cost <= %s
                     AND calls_used + hub_reserved_calls <= %s
                   RETURNING budget_id""",
                (budget_limit, call_limit, session["user_id"], this_month(),
                 budget_limit, call_limit),
            ).fetchone()
        if updated:
            flash("월별 예산과 호출 한도를 변경했습니다.", "success")
        else:
            flash("이미 사용했거나 예약 중인 비용/횟수보다 작은 한도로 변경할 수 없습니다.", "error")
    except (ValueError, InvalidOperation) as e:
        flash(f"입력 오류: {e}", "error")
    return redirect(url_for("dashboard"))


@app.get("/admin")
@admin_required
def admin():
    return render_template("admin.html", **get_admin_data())


@app.post("/admin/services")
@admin_required
def admin_create_service():
    try:
        create_service(request.form.get("service_name"))
        flash("AI 서비스를 등록했습니다.", "success")
    except ValueError as exc:
        flash(str(exc), "error")
    return redirect(url_for("admin"))


@app.post("/admin/models")
@admin_required
def admin_create_model():
    try:
        create_model(request.form.get("service_id"), request.form.get("model_name"),
                     request.form.get("input_per_1m"), request.form.get("output_per_1m"))
        flash("모델과 초기 요금을 등록했습니다.", "success")
    except (ValueError, TypeError) as exc:
        flash(str(exc), "error")
    return redirect(url_for("admin"))


@app.post("/admin/models/<int:model_id>/toggle")
@admin_required
def admin_toggle_model(model_id):
    try:
        active = toggle_model(model_id)
        flash("모델이 활성화되었습니다." if active else "모델이 비활성화되었습니다.", "success")
    except ValueError as exc:
        flash(str(exc), "error")
    return redirect(url_for("admin"))


@app.post("/admin/models/<int:model_id>/pricing")
@admin_required
def admin_change_pricing(model_id):
    try:
        change_pricing(model_id, request.form.get("input_per_1m"),
                       request.form.get("output_per_1m"))
        flash("새 요금 정책을 적용했습니다. 이전 요금은 이력에 보존됩니다.", "success")
    except ValueError as exc:
        flash(str(exc), "error")
    return redirect(url_for("admin"))


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
