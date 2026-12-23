import os


def _env(name, default=None):
    value = os.environ.get(name)
    if isinstance(value, str):
        value = value.strip()
    return value or default


# Copy this file to instance/config.py on the server, then set real secrets
# either as environment variables or literal values below.
BLOG_ADMIN_PASSWORD = _env("BLOG_ADMIN_PASSWORD")
BLOG_ADMIN_PASSWORD_HASH = _env("BLOG_ADMIN_PASSWORD_HASH")
BLOG_ADMIN_LOGIN_PATH = _env("BLOG_ADMIN_LOGIN_PATH", "/__silver-admin-login")
BLOG_VISITOR_PASSWORD = _env("BLOG_VISITOR_PASSWORD")
BLOG_VISITOR_PASSWORD_HASH = _env("BLOG_VISITOR_PASSWORD_HASH")
BLOG_VISITOR_LOGIN_PATH = _env("BLOG_VISITOR_LOGIN_PATH", "/visitor-login")
BLOG_FITNESS_API_READ_TOKEN = _env("BLOG_FITNESS_API_READ_TOKEN")
BLOG_FITNESS_API_WRITE_TOKEN = _env("BLOG_FITNESS_API_WRITE_TOKEN")
BLOG_SECRET_KEY = _env("BLOG_SECRET_KEY")
BLOG_TRUST_PROXY_HEADERS = _env("BLOG_TRUST_PROXY_HEADERS", "false").lower() in (
    "1",
    "true",
    "yes",
    "on",
)
BLOG_AMAP_WEB_SERVICE_KEY = _env("BLOG_AMAP_WEB_SERVICE_KEY", "")
BLOG_DIARY_IMAGE_UPLOAD_DIR = _env("BLOG_DIARY_IMAGE_UPLOAD_DIR")
BLOG_DIARY_IMAGE_MAX_BYTES = _env("BLOG_DIARY_IMAGE_MAX_BYTES", 10 * 1024 * 1024)
BLOG_TIMEZONE = _env("BLOG_TIMEZONE", "Asia/Shanghai")

# Example literal local-only values:
# BLOG_ADMIN_PASSWORD = "change-this-admin-password"
# BLOG_VISITOR_PASSWORD = "change-this-visitor-password"
# BLOG_VISITOR_PASSWORD_HASH = "scrypt:..."
# BLOG_FITNESS_API_READ_TOKEN = "change-this-fitness-read-token"
# BLOG_FITNESS_API_WRITE_TOKEN = "change-this-fitness-write-token"
# BLOG_SECRET_KEY = "change-this-random-secret-key"
