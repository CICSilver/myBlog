import hashlib
import hmac
import os
import secrets
import threading
import time
from functools import wraps
from urllib.parse import urlparse

from flask import (
    abort,
    current_app,
    g,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash


ADMIN_SESSION_KEY = "admin_authenticated"
CSRF_SESSION_KEY = "csrf_token"
VISITOR_SESSION_KEY = "visitor_authenticated"
FITNESS_API_READ_TOKEN_KEY = "BLOG_FITNESS_API_READ_TOKEN"
FITNESS_API_WRITE_TOKEN_KEY = "BLOG_FITNESS_API_WRITE_TOKEN"
VISITOR_RATE_LIMIT_WINDOW_SECONDS = 300
VISITOR_RATE_LIMIT_MAX_FAILURES = 15
VISITOR_RATE_LIMIT_MAX_TRACKED_KEYS = 2048

_visitor_rate_limit_lock = threading.Lock()
_visitor_rate_limit_failures = {}


def current_admin_authenticated():
    return bool(session.get(ADMIN_SESSION_KEY))


def is_visitor_password_enabled():
    password_hash = _get_config_value("BLOG_VISITOR_PASSWORD_HASH")
    configured_password = _get_config_value("BLOG_VISITOR_PASSWORD")
    return _has_text(password_hash) or _has_text(configured_password)


def is_visitor_gate_active():
    if not is_visitor_password_enabled():
        return False

    if current_app.config.get("TESTING") and not current_app.config.get("BLOG_VISITOR_GATE_IN_TESTING"):
        return False

    return True


def current_visitor_authenticated():
    if not is_visitor_password_enabled():
        return True

    if current_admin_authenticated():
        return True

    token = session.get(VISITOR_SESSION_KEY)
    if not isinstance(token, str) or not token:
        return False

    return hmac.compare_digest(token, _visitor_session_fingerprint())


def verify_visitor_password(password):
    if not password or not isinstance(password, str):
        return False

    password_hash = _get_config_value("BLOG_VISITOR_PASSWORD_HASH")
    if _has_text(password_hash):
        try:
            if check_password_hash(password_hash, password):
                return True
        except ValueError:
            pass

    configured_password = _get_config_value("BLOG_VISITOR_PASSWORD")
    if _has_text(configured_password):
        return hmac.compare_digest(configured_password, password)

    return False


def clear_visitor_rate_limits():
    with _visitor_rate_limit_lock:
        _visitor_rate_limit_failures.clear()


def require_visitor_auth():
    if request.path == "/api/fitness" or request.path.startswith("/api/fitness/"):
        return _guard_fitness_api_namespace()

    if not is_visitor_gate_active():
        return None

    if current_visitor_authenticated():
        return None

    if request.endpoint in ("visitor_login", "admin_login", "static", "healthz"):
        return None

    if _expects_json_response() or request.path.startswith("/api/"):
        response = make_response(
            jsonify({"status": "error", "message": "需要输入访客密码后访问。"}),
            401,
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    next_target = _safe_next_url(request.full_path.rstrip("?"))
    visitor_login_path = current_app.config.get("VISITOR_LOGIN_PATH")
    if (
        next_target
        and next_target != "/"
        and urlparse(next_target).path != visitor_login_path
    ):
        response = make_response(redirect(url_for("visitor_login", next=next_target)))
    else:
        response = make_response(redirect(url_for("visitor_login")))
    response.headers["Cache-Control"] = "no-store"
    return response


def visitor_login():
    safe_next = _safe_visitor_next_url(request.values.get("next"))
    if not is_visitor_gate_active() or current_visitor_authenticated():
        return redirect(safe_next or url_for("main.index"))

    error_message = None
    status_code = 200

    if request.method == "POST":
        validate_csrf_token()
        client_key = _get_visitor_rate_limit_key()

        if _is_visitor_rate_limited(client_key):
            error_message = "尝试次数过多，请稍后再试。"
            status_code = 429
        else:
            password = request.form.get("password", "")
            if verify_visitor_password(password):
                _clear_visitor_failures(client_key)
                session[VISITOR_SESSION_KEY] = _visitor_session_fingerprint()
                session.permanent = True
                return redirect(safe_next or url_for("main.index"))

            _record_visitor_failure(client_key)
            error_message = "访客密码不正确，请重试。"

    response = make_response(
        render_template(
            "visitor_login.html",
            error_message=error_message,
            next_url=safe_next,
            meta_description="请输入访客密码以继续访问。",
            site_name="Silver's Blog",
        ),
        status_code,
    )
    response.headers["Cache-Control"] = "no-store"
    return response


def get_csrf_token():
    token = session.get(CSRF_SESSION_KEY)
    if not token:
        token = secrets.token_urlsafe(32)
        session[CSRF_SESSION_KEY] = token
    return token


def validate_csrf_token():
    expected = session.get(CSRF_SESSION_KEY)
    supplied = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token")

    if not expected or not supplied or not hmac.compare_digest(expected, supplied):
        abort(403)


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if current_admin_authenticated():
            return view(*args, **kwargs)

        if _expects_json_response():
            return jsonify({"status": "error", "message": "需要管理员登录。"}), 401

        return redirect(url_for("admin_login", next=request.full_path.rstrip("?")))

    return wrapped


def verify_admin_password(password):
    if not password:
        return False

    password_hash = _get_config_value("BLOG_ADMIN_PASSWORD_HASH")
    if password_hash and check_password_hash(password_hash, password):
        return True

    configured_password = _get_config_value("BLOG_ADMIN_PASSWORD")
    if configured_password:
        return hmac.compare_digest(configured_password, password)

    return False


def admin_login():
    if current_admin_authenticated():
        return redirect(_safe_next_url(request.args.get("next")) or url_for("main.blog_manage"))

    error_message = None

    if request.method == "POST":
        validate_csrf_token()
        password = request.form.get("password", "")

        if verify_admin_password(password):
            session[ADMIN_SESSION_KEY] = True
            session.permanent = True
            return redirect(_safe_next_url(request.form.get("next")) or url_for("main.blog_manage"))

        error_message = "登录失败，请检查管理员密码。"

    return render_template(
        "admin_login.html",
        error_message=error_message,
        next_url=_safe_next_url(request.args.get("next")),
    )


def admin_logout():
    if request.method != "POST":
        abort(405)

    validate_csrf_token()
    session.pop(ADMIN_SESSION_KEY, None)
    session.pop(CSRF_SESSION_KEY, None)
    return jsonify({"status": "success", "message": "已退出登录。"})


def _get_fitness_api_tokens():
    read_token = _get_config_value(FITNESS_API_READ_TOKEN_KEY)
    write_token = _get_config_value(FITNESS_API_WRITE_TOKEN_KEY)
    return (
        read_token if _has_text(read_token) else None,
        write_token if _has_text(write_token) else None,
    )


def _extract_fitness_api_token():
    auth_header = request.headers.get("Authorization")
    if isinstance(auth_header, str) and auth_header.strip():
        parts = auth_header.strip().split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            token = parts[1].strip()
            return token or None
        # 显式传入了非 Bearer 的 Authorization 头，不回退到备选头
        return None

    fallback = request.headers.get("X-Fitness-Token")
    if isinstance(fallback, str):
        token = fallback.strip()
        return token or None

    return None


def _fitness_api_error_response(code, message, status, www_authenticate=None):
    response = make_response(
        jsonify({"status": "error", "code": code, "message": message}),
        status,
    )
    response.headers["Cache-Control"] = "no-store"
    if www_authenticate:
        response.headers["WWW-Authenticate"] = www_authenticate
    return response


def _authenticate_fitness_api(require_write=False):
    read_token, write_token = _get_fitness_api_tokens()
    if not read_token and not write_token:
        return None, _fitness_api_error_response(
            "fitness_api_disabled",
            "健身 API 尚未配置访问令牌。",
            503,
        )

    supplied = _extract_fitness_api_token()
    is_write = bool(
        write_token and supplied and hmac.compare_digest(supplied, write_token)
    )
    is_read = bool(
        read_token and supplied and hmac.compare_digest(supplied, read_token)
    )
    scope = "write" if is_write else ("read" if is_read else None)
    if scope is None:
        return None, _fitness_api_error_response(
            "unauthorized",
            "缺少有效的健身 API 访问令牌。",
            401,
            www_authenticate='Bearer realm="fitness-api"',
        )

    if require_write and scope != "write":
        return None, _fitness_api_error_response(
            "insufficient_scope",
            "当前令牌为只读权限，无法执行写入操作。",
            403,
        )

    g.fitness_api_scope = scope
    return scope, None


def _guard_fitness_api_namespace():
    _, error_response = _authenticate_fitness_api(require_write=False)
    if error_response is not None:
        return error_response

    routing_exc = request.routing_exception
    if routing_exc is not None:
        if getattr(routing_exc, "code", None) == 405:
            return _fitness_api_error_response(
                "method_not_allowed",
                "该健身 API 接口不支持当前请求方法。",
                405,
            )
        return _fitness_api_error_response(
            "not_found",
            "未找到该健身 API 接口。",
            404,
        )

    return None


def fitness_api_auth_required(require_write=False):
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            _, error_response = _authenticate_fitness_api(require_write=require_write)
            if error_response is not None:
                return error_response
            return view(*args, **kwargs)

        return wrapped

    return decorator


def _expects_json_response():
    return (
        request.method not in ("GET", "HEAD")
        or request.accept_mimetypes.best == "application/json"
        or request.headers.get("X-Requested-With") == "XMLHttpRequest"
    )


def _visitor_session_fingerprint():
    secret_key = current_app.secret_key
    if isinstance(secret_key, bytes):
        key_bytes = secret_key
    elif isinstance(secret_key, str):
        key_bytes = secret_key.encode("utf-8")
    elif secret_key is None:
        key_bytes = b""
    else:
        key_bytes = str(secret_key).encode("utf-8")

    password_hash = _get_config_value("BLOG_VISITOR_PASSWORD_HASH")
    configured_password = _get_config_value("BLOG_VISITOR_PASSWORD")
    hash_part = password_hash if _has_text(password_hash) else ""
    plain_part = configured_password if _has_text(configured_password) else ""
    payload = f"{len(hash_part)}:{hash_part}|{len(plain_part)}:{plain_part}".encode("utf-8")
    return hmac.new(key_bytes, payload, hashlib.sha256).hexdigest()


def _get_visitor_rate_limit_key():
    forwarded_for = request.headers.get("X-Forwarded-For", "")
    forwarded_ips = [part.strip() for part in forwarded_for.split(",") if part.strip()]

    if current_app.config.get("BLOG_TRUST_PROXY_HEADERS"):
        if forwarded_ips:
            return forwarded_ips[0]
        real_ip = (request.headers.get("X-Real-IP") or "").strip()
        if real_ip:
            return real_ip
    elif (request.remote_addr or "") in ("127.0.0.1", "::1") and forwarded_ips:
        return forwarded_ips[-1]

    return request.remote_addr or "unknown"


def _prune_expired_failures_locked(now):
    cutoff = now - VISITOR_RATE_LIMIT_WINDOW_SECONDS
    expired_keys = []
    for key, timestamps in _visitor_rate_limit_failures.items():
        fresh = [ts for ts in timestamps if ts > cutoff]
        if fresh:
            _visitor_rate_limit_failures[key] = fresh
        else:
            expired_keys.append(key)

    for key in expired_keys:
        _visitor_rate_limit_failures.pop(key, None)

    excess = len(_visitor_rate_limit_failures) - VISITOR_RATE_LIMIT_MAX_TRACKED_KEYS
    if excess > 0:
        oldest_keys = sorted(
            _visitor_rate_limit_failures,
            key=lambda key: _visitor_rate_limit_failures[key][-1],
        )[:excess]
        for key in oldest_keys:
            _visitor_rate_limit_failures.pop(key, None)


def _is_visitor_rate_limited(client_key):
    now = time.monotonic()
    cutoff = now - VISITOR_RATE_LIMIT_WINDOW_SECONDS
    with _visitor_rate_limit_lock:
        timestamps = _visitor_rate_limit_failures.get(client_key)
        if not timestamps:
            return False
        fresh = [ts for ts in timestamps if ts > cutoff]
        if fresh:
            _visitor_rate_limit_failures[client_key] = fresh
        else:
            _visitor_rate_limit_failures.pop(client_key, None)
        return len(fresh) >= VISITOR_RATE_LIMIT_MAX_FAILURES


def _record_visitor_failure(client_key):
    now = time.monotonic()
    cutoff = now - VISITOR_RATE_LIMIT_WINDOW_SECONDS
    with _visitor_rate_limit_lock:
        timestamps = [ts for ts in _visitor_rate_limit_failures.get(client_key, []) if ts > cutoff]
        timestamps.append(now)
        _visitor_rate_limit_failures[client_key] = timestamps
        if len(_visitor_rate_limit_failures) > VISITOR_RATE_LIMIT_MAX_TRACKED_KEYS:
            _prune_expired_failures_locked(now)


def _clear_visitor_failures(client_key):
    with _visitor_rate_limit_lock:
        _visitor_rate_limit_failures.pop(client_key, None)


def _safe_next_url(next_url):
    if not next_url or not isinstance(next_url, str):
        return None

    if any(ord(ch) < 32 or ord(ch) == 127 for ch in next_url):
        return None

    if not next_url.startswith("/") or next_url.startswith("//") or "\\" in next_url:
        return None

    parsed = urlparse(next_url)
    if parsed.scheme or parsed.netloc:
        return None

    return next_url


def _safe_visitor_next_url(next_url):
    safe_url = _safe_next_url(next_url)
    if not safe_url:
        return None

    visitor_login_path = current_app.config.get("VISITOR_LOGIN_PATH")
    if visitor_login_path and urlparse(safe_url).path == visitor_login_path:
        return None

    return safe_url


def _get_config_value(key):
    env_value = os.environ.get(key)
    if _has_text(env_value):
        return _normalize_secret_value(env_value)

    return _normalize_secret_value(current_app.config.get(key))


def _has_text(value):
    return isinstance(value, str) and value.strip() != ""


def _normalize_secret_value(value):
    if not isinstance(value, str):
        return value

    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        value = value[1:-1].strip()

    return value
