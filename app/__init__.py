from flask import Flask, jsonify
from app.sqlite_store import SQLiteStore
from app.runtime_config import load_runtime
from datetime import timedelta
import os

from app.content_history import (
    default_history_dir,
    list_history,
    restore_snapshot,
    snapshot_content_db,
)

project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 数据库文件路径
runtime_settings = load_runtime(project_root)
db_path = runtime_settings["BLOG_DB_PATH"]

# 确保父目录存在
if runtime_settings["BLOG_ENV"].lower() != "production":
    os.makedirs(os.path.dirname(db_path), exist_ok=True)

# 初始化 SQLite 存储；连接在操作期间按需创建。
blog_db = SQLiteStore(db_path, create=runtime_settings["BLOG_ENV"].lower() != "production")

def create_app():
    app = Flask(__name__, static_folder="../static", template_folder="../templates")
    app.config.from_pyfile(_local_config_path(), silent=True)
    app.config.update(load_runtime(project_root))
    if not _is_development(app):
        from app.sqlite_store import read_documents
        if not os.path.isfile(db_path):
            raise RuntimeError("Production database missing. Restore or explicitly initialize it before startup.")
        read_documents(db_path)
    elif not os.path.exists(db_path) and os.path.exists(os.path.join(project_root, "db", "blog_db.json")) and not os.environ.get("BLOG_DB_PATH"):
        raise RuntimeError("Legacy JSON database found. Run scripts/migrate_sqlite.py before starting the application.")
    app.config["SECRET_KEY"] = _get_secret_key(app)
    app.config["ADMIN_LOGIN_PATH"] = _get_admin_login_path(app)
    app.config["VISITOR_LOGIN_PATH"] = _get_visitor_login_path(app)
    app.config["BLOG_CONTENT_HISTORY_DIR"] = _get_content_history_dir(app)
    app.config["BLOG_COVER_UPLOAD_DIR"] = _get_cover_upload_dir(app)
    app.config["BLOG_COVER_MAX_BYTES"] = _get_cover_max_bytes(app)
    app.config["BLOG_ARTICLE_IMAGE_UPLOAD_DIR"] = _get_article_image_upload_dir(app)
    app.config["BLOG_ARTICLE_IMAGE_MAX_BYTES"] = _get_article_image_max_bytes(app)
    amap_web_service_key = _get_config_value(app, "BLOG_AMAP_WEB_SERVICE_KEY", "")
    app.config["BLOG_AMAP_WEB_SERVICE_KEY"] = (
        amap_web_service_key.strip()
        if isinstance(amap_web_service_key, str)
        else ""
    )
    app.config["BLOG_DIARY_IMAGE_UPLOAD_DIR"] = _get_config_value(
        app,
        "BLOG_DIARY_IMAGE_UPLOAD_DIR",
    ) or os.path.join(
        project_root,
        "instance",
        "uploads",
        "diaries",
    )
    app.config["BLOG_DIARY_IMAGE_MAX_BYTES"] = int(
        _get_config_value(app, "BLOG_DIARY_IMAGE_MAX_BYTES", 10 * 1024 * 1024)
    )
    app.config["BLOG_BOOKS_DIR"] = _get_books_dir(app)
    app.config["BLOG_BOOK_MAX_BYTES"] = _get_book_max_bytes(app)
    app.config["BLOG_TIMEZONE"] = _get_config_value(
        app,
        "BLOG_TIMEZONE",
        "Asia/Shanghai",
    )
    app.config["BLOG_TRUST_PROXY_HEADERS"] = _get_bool_config_value(
        app,
        "BLOG_TRUST_PROXY_HEADERS",
        False,
    )
    app.config["BLOG_DB_PATH"] = db_path
    app.permanent_session_lifetime = timedelta(days=14)

    from app.routes import main
    from app.auth import (
        admin_login,
        current_admin_authenticated,
        current_visitor_authenticated,
        get_csrf_token,
        is_visitor_password_enabled,
        require_visitor_auth,
        visitor_login,
    )

    app.register_blueprint(main)
    from app.fitness_api import fitness_api
    app.register_blueprint(fitness_api)
    app.add_url_rule(
        app.config["ADMIN_LOGIN_PATH"],
        endpoint="admin_login",
        view_func=admin_login,
        methods=["GET", "POST"],
    )
    app.add_url_rule(
        app.config["VISITOR_LOGIN_PATH"],
        endpoint="visitor_login",
        view_func=visitor_login,
        methods=["GET", "POST"],
    )
    app.add_url_rule(
        "/healthz",
        endpoint="healthz",
        view_func=healthz,
        methods=["GET"],
    )
    app.before_request(require_visitor_auth)

    @app.context_processor
    def inject_auth_context():
        return {
            "current_admin_authenticated": current_admin_authenticated,
            "current_visitor_authenticated": current_visitor_authenticated,
            "visitor_password_enabled": is_visitor_password_enabled,
            "csrf_token": get_csrf_token,
        }

    _register_history_commands(app)

    return app


def _local_config_path():
    return os.path.join(project_root, "instance", "config.py")


def _get_config_value(app, key, default=None):
    return os.environ.get(key) or app.config.get(key, default)


def _get_bool_config_value(app, key, default=False):
    value = _get_config_value(app, key, default)
    if isinstance(value, bool):
        return value

    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")

    return bool(value)


def _is_development(app):
    return str(_get_config_value(app, "BLOG_ENV", "development")).lower() != "production"


def _get_secret_key(app):
    secret_key = _get_config_value(app, "BLOG_SECRET_KEY")
    if secret_key:
        return secret_key

    if _is_development(app):
        return "dev-only-change-this-secret-key"

    raise RuntimeError("BLOG_SECRET_KEY must be configured in production.")


def healthz():
    return jsonify({"status": "ok"}), 200


def _get_admin_login_path(app):
    path = _get_config_value(app, "BLOG_ADMIN_LOGIN_PATH", "/__silver-admin-login")
    if not path.startswith("/"):
        path = "/" + path
    return path


def _get_visitor_login_path(app):
    path = _get_config_value(app, "BLOG_VISITOR_LOGIN_PATH", "/visitor-login")
    if not path.startswith("/"):
        path = "/" + path
    return path


def _get_content_history_dir(app):
    return _get_config_value(app, "BLOG_CONTENT_HISTORY_DIR") or default_history_dir()


def _get_cover_upload_dir(app):
    return _get_config_value(app, "BLOG_COVER_UPLOAD_DIR") or os.path.join(
        project_root,
        "instance",
        "uploads",
        "covers",
    )


def _get_cover_max_bytes(app):
    return int(_get_config_value(app, "BLOG_COVER_MAX_BYTES", 5 * 1024 * 1024))


def _get_article_image_upload_dir(app):
    return _get_config_value(app, "BLOG_ARTICLE_IMAGE_UPLOAD_DIR") or os.path.join(
        project_root,
        "instance",
        "uploads",
        "articles",
    )


def _get_article_image_max_bytes(app):
    return int(_get_config_value(app, "BLOG_ARTICLE_IMAGE_MAX_BYTES", 10 * 1024 * 1024))


def _get_books_dir(app):
    configured = _get_config_value(app, "BLOG_BOOKS_DIR")
    if configured:
        return configured

    history_dir = app.config.get("BLOG_CONTENT_HISTORY_DIR")
    if not _is_development(app) and history_dir:
        from pathlib import Path

        resolved_history = Path(history_dir).resolve()
        resolved_root = Path(project_root).resolve()
        if not resolved_history.is_relative_to(resolved_root):
            return os.path.join(os.path.dirname(os.path.abspath(history_dir)), "books")

    return os.path.join(project_root, "instance", "books")


def _get_book_max_bytes(app):
    return int(_get_config_value(app, "BLOG_BOOK_MAX_BYTES", 60 * 1024 * 1024))


def _register_history_commands(app):
    import click

    @app.cli.command("history-snapshot")
    @click.option("--reason", default="manual", help="Snapshot reason recorded in manifest.")
    def history_snapshot(reason):
        entry = snapshot_content_db(
            app.config["BLOG_DB_PATH"],
            reason,
            history_dir=app.config["BLOG_CONTENT_HISTORY_DIR"],
        )
        if entry is None:
            click.echo("No database file exists yet.")
            return
        click.echo(entry["path"])

    @app.cli.command("history-list")
    @click.option("--limit", default=20, show_default=True, help="Maximum entries to show.")
    def history_list(limit):
        entries = list_history(app.config["BLOG_CONTENT_HISTORY_DIR"], limit=limit)
        if not entries:
            click.echo("No history snapshots found.")
            return
        for entry in entries:
            click.echo(
                "{0}  {1}  {2}".format(
                    entry.get("timestamp", ""),
                    entry.get("reason", ""),
                    entry.get("path", ""),
                )
            )

    @app.cli.command("history-restore")
    @click.argument("snapshot_path")
    @click.option("--service-stopped", is_flag=True, help="Confirm all app processes are stopped; current DB and WAL will be quarantined.")
    def history_restore(snapshot_path, service_stopped):
        if not service_stopped:
            raise click.ClickException("Stop all app processes and pass --service-stopped.")
        from app.file_lock import file_lock
        with file_lock(app.config["BLOG_MAINTENANCE_LOCK"]):
            if not _is_development(app) and os.name != "nt":
                import subprocess
                service = app.config.get("MYBLOG_SERVICE", "myblog.service")
                if subprocess.run(["systemctl", "is-active", "--quiet", service], timeout=10).returncode == 0:
                    raise click.ClickException("Service is still active. Use maintenance.py restore --confirm-stop.")
            restore_snapshot(snapshot_path, app.config["BLOG_DB_PATH"], service_stopped=True, sqlite_target=True)
        snapshot_content_db(
            app.config["BLOG_DB_PATH"],
            "post-restore",
            history_dir=app.config["BLOG_CONTENT_HISTORY_DIR"],
        )
        click.echo("Restored {0}".format(snapshot_path))

    @app.cli.command("article-views-compact")
    @click.option(
        "--apply",
        "apply_changes",
        is_flag=True,
        help="Rewrite article_views after creating history snapshots.",
    )
    def article_views_compact(apply_changes):
        from app.database import DatabaseHelper

        helper = DatabaseHelper()
        if apply_changes:
            snapshot_content_db(
                app.config["BLOG_DB_PATH"],
                "pre-compact-article-views",
                history_dir=app.config["BLOG_CONTENT_HISTORY_DIR"],
            )

        stats = helper.compact_article_views(apply_changes=apply_changes)

        if apply_changes:
            snapshot_content_db(
                app.config["BLOG_DB_PATH"],
                "post-compact-article-views",
                history_dir=app.config["BLOG_CONTENT_HISTORY_DIR"],
            )

        click.echo("applied: {0}".format("yes" if stats["applied"] else "no"))
        click.echo("total_records: {0}".format(stats["total_records"]))
        click.echo("excluded_ip_records: {0}".format(stats["excluded_ip_records"]))
        click.echo("loopback_records: {0}".format(stats["loopback_records"]))
        click.echo("crawler_ip_records: {0}".format(stats["crawler_ip_records"]))
        click.echo("merged_duplicate_records: {0}".format(stats["merged_duplicate_records"]))
        click.echo("compacted_records: {0}".format(stats["compacted_records"]))
        click.echo("removed_records: {0}".format(stats["removed_records"]))
