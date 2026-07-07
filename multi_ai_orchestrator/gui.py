"""FastAPI admin GUI for the orchestrator."""

from __future__ import annotations

import json
import os
from html import escape as html_escape
from pathlib import Path
import sys
import threading
import time
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import quote_plus, urlencode

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
import uvicorn

from .admin.service import AdminService, EDITABLE_RUNTIME_KEYS
from .config import AppConfig
from .exceptions import CommandError, LockBusyError, OrchestratorError


_GUI_RESTART_LOCK = threading.Lock()
_GUI_RESTART_SCHEDULED = False
GUI_RESTART_ARGV_ENV = "MULTI_AI_ORCHESTRATOR_GUI_RESTART_ARGV_JSON"


class GuiRunScheduler:
    """Run periodic orchestration only while the GUI process is alive."""

    def __init__(self, service: AdminService, poll_seconds: float = 5.0) -> None:
        self.service = service
        self.poll_seconds = max(1.0, poll_seconds)
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._next_run_epoch = 0.0
        self._last_interval_minutes = 0

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, name="gui-run-scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=5)
        self.service.set_gui_scheduler_runtime_status(running=False, next_run_at="")
        self.service.stop_gui_owned_runs(actor="gui-shutdown")

    def _run_loop(self) -> None:
        self.service.set_gui_scheduler_runtime_status(running=True, next_run_at="")
        while not self._stop_event.is_set():
            try:
                self._tick()
            except Exception as exc:  # pragma: no cover - protects the live GUI scheduler thread.
                self.service.set_gui_scheduler_runtime_status(last_error=str(exc))
            self._stop_event.wait(self.poll_seconds)
        self.service.set_gui_scheduler_runtime_status(running=False, next_run_at="")

    def _tick(self) -> None:
        enabled = self.service.gui_scheduler_enabled()
        interval_minutes = self.service.gui_scheduler_interval_minutes()
        now = time.time()
        if not enabled:
            self._next_run_epoch = 0.0
            self._last_interval_minutes = interval_minutes
            self.service.set_gui_scheduler_runtime_status(running=True, next_run_at="")
            return
        if self._next_run_epoch <= 0 or interval_minutes != self._last_interval_minutes:
            self._next_run_epoch = now + interval_minutes * 60
            self._last_interval_minutes = interval_minutes
        if now >= self._next_run_epoch:
            try:
                run = self.service.start_run_once(actor="gui-scheduler")
                self.service.set_gui_scheduler_runtime_status(last_started_run_id=run.run_id, last_error="")
                self._next_run_epoch = time.time() + interval_minutes * 60
            except LockBusyError as exc:
                self.service.set_gui_scheduler_runtime_status(last_error=str(exc))
                self._next_run_epoch = time.time() + min(60, interval_minutes * 60)
            except Exception as exc:
                self.service.set_gui_scheduler_runtime_status(last_error=str(exc))
                self._next_run_epoch = time.time() + interval_minutes * 60
        self.service.set_gui_scheduler_runtime_status(
            running=True,
            next_run_at=self._format_epoch(self._next_run_epoch),
        )

    def _format_epoch(self, epoch: float) -> str:
        if epoch <= 0:
            return ""
        return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _canonical_gui_restart_argv(host: str = "127.0.0.1", port: int = 8765) -> list[str]:
    return [
        sys.executable,
        "-m",
        "multi_ai_orchestrator.cli",
        "gui",
        "--host",
        str(host),
        "--port",
        str(port),
    ]


def _set_gui_restart_argv(host: str = "127.0.0.1", port: int = 8765) -> list[str]:
    argv = _canonical_gui_restart_argv(host, port)
    os.environ[GUI_RESTART_ARGV_ENV] = json.dumps(argv)
    return argv


def _gui_restart_argv() -> list[str]:
    configured = os.environ.get(GUI_RESTART_ARGV_ENV, "").strip()
    if configured:
        try:
            payload = json.loads(configured)
        except json.JSONDecodeError:
            payload = []
        if isinstance(payload, list) and payload and all(isinstance(item, str) and item for item in payload):
            return payload

    argv_tail = list(sys.argv[1:])
    if argv_tail and argv_tail[0] == "gui":
        return [sys.executable, "-m", "multi_ai_orchestrator.cli", *argv_tail]
    if "gui" in argv_tail:
        gui_index = argv_tail.index("gui")
        return [sys.executable, "-m", "multi_ai_orchestrator.cli", *argv_tail[gui_index:]]
    return _canonical_gui_restart_argv()


def _schedule_gui_restart(config: AppConfig, reason: str = "", delay_seconds: float = 0.75) -> dict:
    """Restart the current GUI process after the HTTP response can be sent."""
    global _GUI_RESTART_SCHEDULED
    with _GUI_RESTART_LOCK:
        if _GUI_RESTART_SCHEDULED:
            return {
                "scheduled": False,
                "already_scheduled": True,
                "delay_seconds": delay_seconds,
                "reason": reason,
            }
        _GUI_RESTART_SCHEDULED = True

    def restart_process() -> None:
        try:
            env = os.environ.copy()
            app_root = str(config.app_root)
            pythonpath = env.get("PYTHONPATH", "")
            paths = [item for item in pythonpath.split(os.pathsep) if item]
            if app_root not in paths:
                env["PYTHONPATH"] = os.pathsep.join([app_root, *paths])
            os.chdir(app_root)
            argv = _gui_restart_argv()
            os.execvpe(argv[0], argv, env)
        except Exception as exc:  # pragma: no cover - only reachable if exec fails in the live GUI process.
            log_path = config.runtime_dir / "gui.restart.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_path.write_text(
                "\n".join(
                    [
                        f"{datetime.now(timezone.utc).isoformat()} GUI restart failed",
                        f"reason={reason}",
                        f"error={exc}",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

    timer = threading.Timer(max(0.1, delay_seconds), restart_process)
    timer.daemon = True
    timer.start()
    return {
        "scheduled": True,
        "already_scheduled": False,
        "delay_seconds": delay_seconds,
        "reason": reason,
    }


def create_app(config: Optional[AppConfig] = None) -> FastAPI:
    cfg = config or AppConfig.from_env()
    service = AdminService(cfg)
    templates_dir = Path(__file__).resolve().parent / "admin" / "templates"
    static_dir = Path(__file__).resolve().parent / "admin" / "static"
    static_css_path = static_dir / "admin.css"
    office_css_path = static_dir / "office.css"
    office_js_path = static_dir / "office.js"
    static_css_version = int(static_css_path.stat().st_mtime) if static_css_path.exists() else 0
    office_css_version = int(office_css_path.stat().st_mtime) if office_css_path.exists() else 0
    office_js_version = int(office_js_path.stat().st_mtime) if office_js_path.exists() else 0
    templates = Jinja2Templates(directory=str(templates_dir))
    templates.env.filters["urlencode"] = lambda value: quote_plus(str(value))
    templates.env.filters["localtime"] = lambda value: service.format_timestamp(value)
    jira_base_url = cfg.jira_base_url.rstrip("/")
    templates.env.globals["jira_issue_url"] = (
        (lambda jira_key: f"{jira_base_url}/browse/{jira_key}" if jira_base_url and jira_key else "")
    )
    templates.env.globals["static_css_url"] = f"/static/admin.css?v={static_css_version}"
    templates.env.globals["static_office_css_url"] = f"/static/office.css?v={office_css_version}"
    templates.env.globals["static_office_js_url"] = f"/static/office.js?v={office_js_version}"

    app = FastAPI(title="Multi AI Orchestrator", docs_url=None, redoc_url=None)
    app.state.admin_service = service
    app.state.templates = templates
    app.state.gui_restart_scheduler = _schedule_gui_restart
    app.state.gui_run_scheduler = GuiRunScheduler(service)
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    @app.on_event("startup")
    async def start_gui_run_scheduler() -> None:
        app.state.gui_run_scheduler.start()

    @app.on_event("shutdown")
    async def stop_gui_run_scheduler() -> None:
        app.state.gui_run_scheduler.stop()

    def render(request: Request, template_name: str, **context):
        return templates.TemplateResponse(
            request,
            template_name,
            {
                "request": request,
                "notice": request.query_params.get("notice", ""),
                "error": request.query_params.get("error", ""),
                "display_timezone_label": service.display_timezone_label(),
                **context,
            },
        )

    def redirect_back(request: Request, fallback: str, notice: str = "", error: str = "") -> RedirectResponse:
        target = request.headers.get("referer") or fallback
        params = {}
        if notice:
            params["notice"] = notice
        if error:
            params["error"] = error
        if params:
            separator = "&" if "?" in target else "?"
            target = target + separator + urlencode(params)
        return RedirectResponse(url=target, status_code=303)

    def actor(request: Request) -> str:
        client = request.client.host if request.client else "localhost"
        return f"gui:{client}"

    def restart_gui_response(request: Request, reason: str) -> JSONResponse:
        svc: AdminService = request.app.state.admin_service
        try:
            payload = svc.request_gui_restart(actor=actor(request), reason=reason)
            scheduler = request.app.state.gui_restart_scheduler
            payload["restart"] = scheduler(cfg, reason)
            return JSONResponse(payload)
        except OrchestratorError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.get("/")
    async def office(request: Request):
        svc: AdminService = request.app.state.admin_service
        return render(request, "office.html", office_state=svc.office_state())

    @app.get("/dashboard")
    async def dashboard(request: Request):
        svc: AdminService = request.app.state.admin_service
        return render(
            request,
            "dashboard.html",
            dashboard=svc.dashboard_snapshot(),
            recent_runs=svc.list_run_entries()[:10],
            recent_actions=svc.list_operator_action_entries()[:10],
        )

    @app.get("/planning")
    async def planning(request: Request):
        svc: AdminService = request.app.state.admin_service
        office_state = svc.office_state()
        return render(
            request,
            "planning.html",
            office_state=office_state,
            planning=office_state["planning"],
        )

    @app.post("/actions/planning/parents/create")
    async def action_create_planning_parent(
        request: Request,
        jira_key: str = Form(""),
        summary: str = Form(""),
        description: str = Form(""),
        acceptance: str = Form(""),
        labels: str = Form(""),
        repo: str = Form(""),
        base_branch: str = Form(""),
        phase: str = Form(""),
    ):
        svc: AdminService = request.app.state.admin_service
        try:
            key = svc.create_planning_parent(
                jira_key=jira_key,
                summary=summary,
                description=description,
                acceptance=acceptance,
                labels=labels,
                repo=repo,
                base_branch=base_branch,
                phase=phase,
                actor=actor(request),
            )
            return redirect_back(request, "/planning", notice=f"{key} 부모 작업을 생성했습니다")
        except OrchestratorError as exc:
            return redirect_back(request, "/planning", error=str(exc))

    @app.post("/actions/planning/parents/update")
    async def action_update_planning_parent(
        request: Request,
        jira_key: str = Form(""),
        summary: str = Form(""),
        description: str = Form(""),
        acceptance: str = Form(""),
        labels: str = Form(""),
        repo: str = Form(""),
        base_branch: str = Form(""),
        phase: str = Form(""),
    ):
        svc: AdminService = request.app.state.admin_service
        try:
            key = svc.update_planning_parent(
                jira_key,
                summary=summary,
                description=description,
                acceptance=acceptance,
                labels=labels,
                repo=repo,
                base_branch=base_branch,
                phase=phase,
                actor=actor(request),
            )
            return redirect_back(request, "/planning", notice=f"{key} 부모 작업 지시사항을 수정했습니다")
        except OrchestratorError as exc:
            return redirect_back(request, "/planning", error=str(exc))

    @app.post("/actions/planning/subtasks/create")
    async def action_create_planning_subtask(
        request: Request,
        parent_key: str = Form(""),
        jira_key: str = Form(""),
        title: str = Form(""),
        description: str = Form(""),
        acceptance: str = Form(""),
        allowed_paths: str = Form(""),
        tests: str = Form(""),
        dependencies: str = Form(""),
        repo: str = Form(""),
        base_branch: str = Form(""),
        status: str = Form(""),
    ):
        svc: AdminService = request.app.state.admin_service
        try:
            key = svc.create_planning_subtask(
                parent_key=parent_key,
                jira_key=jira_key,
                title=title,
                description=description,
                acceptance=acceptance,
                allowed_paths=allowed_paths,
                tests=tests,
                dependencies=dependencies,
                repo=repo,
                base_branch=base_branch,
                status=status,
                actor=actor(request),
            )
            return redirect_back(request, "/planning", notice=f"{key} 서브태스크를 생성했습니다")
        except OrchestratorError as exc:
            return redirect_back(request, "/planning", error=str(exc))

    @app.post("/actions/planning/subtasks/update")
    async def action_update_planning_subtask(
        request: Request,
        jira_key: str = Form(""),
        title: str = Form(""),
        description: str = Form(""),
        acceptance: str = Form(""),
        allowed_paths: str = Form(""),
        tests: str = Form(""),
        dependencies: str = Form(""),
        status: str = Form(""),
    ):
        svc: AdminService = request.app.state.admin_service
        try:
            key = svc.update_planning_subtask(
                jira_key,
                title=title,
                description=description,
                acceptance=acceptance,
                allowed_paths=allowed_paths,
                tests=tests,
                dependencies=dependencies,
                status=status,
                actor=actor(request),
            )
            return redirect_back(request, "/planning", notice=f"{key} 서브태스크 지시사항을 수정했습니다")
        except OrchestratorError as exc:
            return redirect_back(request, "/planning", error=str(exc))

    @app.get("/api/office/state")
    async def office_state(request: Request):
        svc: AdminService = request.app.state.admin_service
        return JSONResponse(svc.office_state())

    @app.post("/api/office/employees/assignments")
    async def office_role_assignment(request: Request):
        svc: AdminService = request.app.state.admin_service
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        try:
            return JSONResponse(
                svc.update_office_role_assignment(
                    str(payload.get("role_key") or ""),
                    str(payload.get("employee_key") or ""),
                    str(payload.get("fallback_employee_key") or ""),
                    actor=actor(request),
                )
            )
        except OrchestratorError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/office/providers")
    async def office_provider_create(request: Request):
        svc: AdminService = request.app.state.admin_service
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        try:
            return JSONResponse(svc.register_office_provider(payload, actor=actor(request)))
        except OrchestratorError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/office/secretary/messages")
    async def office_secretary_message(request: Request):
        svc: AdminService = request.app.state.admin_service
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        try:
            return JSONResponse(svc.office_secretary_message(str(payload.get("message") or ""), actor=actor(request)))
        except OrchestratorError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/office/secretary/autonomy")
    async def office_secretary_autonomy(request: Request):
        svc: AdminService = request.app.state.admin_service
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        try:
            return JSONResponse(
                svc.update_office_secretary_autonomy(
                    str(payload.get("mode") or ""),
                    confirmed=bool(payload.get("confirmed")),
                    actor=actor(request),
                )
            )
        except OrchestratorError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/office/secretary/profile")
    async def office_secretary_profile(request: Request):
        svc: AdminService = request.app.state.admin_service
        try:
            payload = await request.json()
            return JSONResponse(
                svc.update_office_secretary_profile(
                    str(payload.get("profile") or ""),
                    actor=actor(request),
                )
            )
        except OrchestratorError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.get("/api/office/secretary/session")
    async def office_secretary_session(request: Request):
        svc: AdminService = request.app.state.admin_service
        return JSONResponse(svc.get_office_secretary_session())

    @app.post("/api/office/secretary/session")
    async def office_secretary_session_save(request: Request):
        svc: AdminService = request.app.state.admin_service
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        messages = payload.get("messages") if isinstance(payload, dict) else []
        if not isinstance(messages, list):
            messages = []
        return JSONResponse(svc.save_office_secretary_session(messages, actor=actor(request)))

    @app.delete("/api/office/secretary/session")
    async def office_secretary_session_reset(request: Request):
        svc: AdminService = request.app.state.admin_service
        return JSONResponse(svc.reset_office_secretary_session(actor=actor(request)))

    @app.post("/api/office/restart")
    async def office_restart(request: Request):
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        reason = str(payload.get("reason") or "AI Office에서 GUI 재시작을 요청했습니다.")
        return restart_gui_response(request, reason)

    @app.post("/api/office/commands/{command_id}/confirm")
    async def office_command_confirm(request: Request, command_id: str):
        if command_id.strip().lower() in {"restart-gui", "gui-restart", "restart-office", "office-restart"}:
            return restart_gui_response(request, "비서 확인 명령으로 GUI 재시작을 요청했습니다.")
        svc: AdminService = request.app.state.admin_service
        try:
            return JSONResponse(svc.confirm_office_command(command_id, actor=actor(request)))
        except OrchestratorError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.get("/parents")
    async def parents(request: Request):
        svc: AdminService = request.app.state.admin_service
        return render(request, "parents.html", parents=svc.list_parent_views())

    @app.get("/parents/{jira_key}")
    async def parent_detail(request: Request, jira_key: str):
        svc: AdminService = request.app.state.admin_service
        return render(request, "parent_detail.html", detail=svc.get_parent_detail(jira_key))

    @app.get("/subtasks")
    async def subtasks(request: Request, status: str = ""):
        svc: AdminService = request.app.state.admin_service
        subtask_views = svc.list_subtask_views(status=status)
        return render(
            request,
            "subtasks.html",
            subtasks=subtask_views,
            selected_status=status,
            subtask_diagram=svc.build_subtask_relationship_diagram(subtask_views),
        )

    @app.get("/subtasks/{jira_key}")
    async def subtask_detail(request: Request, jira_key: str):
        svc: AdminService = request.app.state.admin_service
        return render(request, "subtask_detail.html", detail=svc.get_subtask_detail(jira_key))

    @app.get("/preview/{jira_key}")
    async def subtask_preview(request: Request, jira_key: str):
        svc: AdminService = request.app.state.admin_service
        try:
            session = svc.start_subtask_preview(jira_key, actor(request))
        except OrchestratorError as exc:
            error = str(exc).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            html = f"""
<!doctype html>
<html lang="ko">
  <head>
    <meta charset="utf-8">
    <title>Preview Failed</title>
  </head>
  <body>
    <p>프리뷰 시작에 실패했습니다.</p>
    <pre>{error}</pre>
    <script>
      try {{
        if (window.opener && !window.opener.closed) {{
          window.opener.location.reload();
        }}
      }} catch (_error) {{
        // Ignore opener access errors.
      }}
    </script>
  </body>
</html>
"""
            return HTMLResponse(content=html, status_code=500)
        preview_url = str(session.get("base_url") or f"/subtasks/{jira_key}")
        escaped_preview_url = preview_url.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        html = f"""
<!doctype html>
<html lang="ko">
  <head>
    <meta charset="utf-8">
    <title>Preview Ready</title>
  </head>
  <body>
    <p>프리뷰를 준비했습니다. 자동으로 이동하지 않으면 <a href="{escaped_preview_url}">여기</a>를 눌러주세요.</p>
    <script>
      try {{
        if (window.opener && !window.opener.closed) {{
          window.opener.location.reload();
        }}
      }} catch (_error) {{
        // Ignore opener access errors.
      }}
      window.location.replace({preview_url!r});
    </script>
  </body>
</html>
"""
        return HTMLResponse(content=html)

    @app.get("/api/subtasks/{jira_key}/preview-status")
    async def subtask_preview_status(request: Request, jira_key: str):
        svc: AdminService = request.app.state.admin_service
        try:
            payload = svc.get_subtask_preview_status(jira_key)
        except OrchestratorError as exc:
            return JSONResponse({"jira_key": jira_key, "error": str(exc)}, status_code=404)
        return JSONResponse(payload)

    @app.post("/actions/subtasks/{jira_key}/preview/start")
    async def action_start_subtask_preview(request: Request, jira_key: str):
        svc: AdminService = request.app.state.admin_service
        try:
            result = svc.start_subtask_preview_async(jira_key, actor(request))
        except OrchestratorError as exc:
            return redirect_back(request, f"/subtasks/{jira_key}", error=str(exc))
        status = str(result.get("status") or "starting")
        notice = f"{jira_key} preview {status}"
        return redirect_back(request, f"/subtasks/{jira_key}", notice=notice)

    @app.get("/runs")
    async def runs(request: Request):
        svc: AdminService = request.app.state.admin_service
        return render(request, "runs.html", runs=svc.list_run_entries(), actions=svc.list_operator_action_entries())

    @app.get("/requests")
    async def request_tasks(request: Request, suggestion_order: str = "newest"):
        svc: AdminService = request.app.state.admin_service
        return render(
            request,
            "request_tasks.html",
            request_tasks=svc.request_task_list(suggestion_order=suggestion_order),
        )

    @app.get("/requests/operator-suggestions")
    async def request_operator_suggestions(request: Request, suggestion_order: str = "newest"):
        svc: AdminService = request.app.state.admin_service
        return render(
            request,
            "_operator_suggestions_card.html",
            request_tasks=svc.request_task_list(suggestion_order=suggestion_order),
        )

    @app.get("/suggestions")
    async def suggestions() -> RedirectResponse:
        return RedirectResponse(url="/requests", status_code=303)

    @app.get("/dependencies/suggestions")
    async def dependency_suggestions_compat() -> RedirectResponse:
        return RedirectResponse(url="/requests", status_code=303)

    @app.get("/handoffs/{handoff_id}")
    async def handoff_detail(request: Request, handoff_id: int):
        svc: AdminService = request.app.state.admin_service
        handoff = svc.get_manual_handoff_view(handoff_id)
        sensitive_output = (
            svc.get_sensitive_output_request_view(handoff.source_id)
            if handoff.source_type == "sensitive_output_request" and handoff.source_id
            else None
        )
        return render(
            request,
            "handoff_detail.html",
            handoff=handoff,
            chat_state=svc.get_manual_handoff_chat_state(handoff_id),
            sensitive_output=sensitive_output,
        )

    @app.get("/api/handoffs/{handoff_id}/chat")
    async def handoff_chat_state(request: Request, handoff_id: int):
        svc: AdminService = request.app.state.admin_service
        try:
            return JSONResponse(svc.get_manual_handoff_chat_state(handoff_id))
        except OrchestratorError as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)

    @app.post("/api/handoffs/{handoff_id}/chat/start")
    async def handoff_chat_start(request: Request, handoff_id: int):
        svc: AdminService = request.app.state.admin_service
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        provider = str(payload.get("provider") or "")
        try:
            return JSONResponse(svc.start_manual_handoff_chat(handoff_id, provider=provider, actor=actor(request)))
        except OrchestratorError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/handoffs/{handoff_id}/chat/message")
    async def handoff_chat_message(request: Request, handoff_id: int):
        svc: AdminService = request.app.state.admin_service
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        message = str(payload.get("message") or "")
        try:
            return JSONResponse(svc.send_manual_handoff_chat_message(handoff_id, message, actor=actor(request)))
        except OrchestratorError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/handoffs/{handoff_id}/chat/stop")
    async def handoff_chat_stop(request: Request, handoff_id: int):
        svc: AdminService = request.app.state.admin_service
        try:
            return JSONResponse(svc.stop_manual_handoff_chat(handoff_id, actor=actor(request)))
        except OrchestratorError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.get("/runs/{run_id}")
    async def run_detail(request: Request, run_id: int):
        svc: AdminService = request.app.state.admin_service
        return render(request, "run_detail.html", detail=svc.get_run_detail(run_id))

    @app.get("/settings")
    async def settings(request: Request):
        svc: AdminService = request.app.state.admin_service
        return render(request, "settings.html", settings=svc.settings_view())

    @app.get("/files")
    async def file_view(request: Request, path: str):
        svc: AdminService = request.app.state.admin_service
        safe = svc.safe_file_path(path)
        if safe is None:
            raise HTTPException(status_code=404, detail="File not found")
        return FileResponse(path=safe)

    @app.get("/files/text")
    async def file_text_view(request: Request, path: str, mask: str = ""):
        svc: AdminService = request.app.state.admin_service
        preview = svc.safe_text_file_preview(path, mask=mask)
        if preview is None:
            raise HTTPException(status_code=404, detail="File not found")
        html = f"""
<!doctype html>
<html lang="ko">
  <head>
    <meta charset="utf-8">
    <title>File Preview</title>
    <style>
      body {{
        margin: 0;
        padding: 24px;
        font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
        background: #0f172a;
        color: #e2e8f0;
      }}
      .meta {{
        margin-bottom: 16px;
        font-family: system-ui, -apple-system, BlinkMacSystemFont, sans-serif;
      }}
      .badge {{
        display: inline-block;
        margin-left: 8px;
        padding: 2px 8px;
        border-radius: 999px;
        background: #1e293b;
        color: #93c5fd;
        font-size: 12px;
      }}
      pre {{
        margin: 0;
        padding: 16px;
        border-radius: 12px;
        background: #111827;
        border: 1px solid #334155;
        white-space: pre-wrap;
        word-break: break-word;
      }}
    </style>
  </head>
  <body>
    <div class="meta">
      <div><strong>{preview["path"]}</strong>{'<span class="badge">masked env preview</span>' if preview["mask"] == "env" else ''}</div>
    </div>
    <pre>{preview["html_content"]}</pre>
  </body>
</html>
"""
        return HTMLResponse(content=html)

    @app.get("/sensitive-outputs/{request_id}/diff")
    async def sensitive_output_diff_view(request: Request, request_id: int):
        svc: AdminService = request.app.state.admin_service
        preview = svc.sensitive_output_diff_preview(request_id)
        if preview is None:
            raise HTTPException(status_code=404, detail="Diff not found")
        html = f"""
<!doctype html>
<html lang="ko">
  <head>
    <meta charset="utf-8">
    <title>{html_escape(preview["title"])}</title>
    <style>
      body {{
        margin: 0;
        padding: 24px;
        font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
        background: #0f172a;
        color: #e2e8f0;
      }}
      .meta {{
        margin-bottom: 16px;
        font-family: system-ui, -apple-system, BlinkMacSystemFont, sans-serif;
      }}
      .badge {{
        display: inline-block;
        margin-left: 8px;
        padding: 2px 8px;
        border-radius: 999px;
        background: #1e293b;
        color: #93c5fd;
        font-size: 12px;
      }}
      pre {{
        margin: 0;
        padding: 16px;
        border-radius: 12px;
        background: #111827;
        border: 1px solid #334155;
        white-space: pre-wrap;
        word-break: break-word;
      }}
    </style>
  </head>
  <body>
    <div class="meta">
      <div><strong>{html_escape(preview["path"])}</strong><span class="badge">sensitive output diff</span></div>
    </div>
    <pre>{preview["html_content"]}</pre>
  </body>
</html>
"""
        return HTMLResponse(content=html)

    @app.post("/actions/run-once")
    async def action_run_once(request: Request):
        svc: AdminService = request.app.state.admin_service
        try:
            run = svc.start_run_once(actor(request))
            return redirect_back(request, "/", notice=f"run-once started (run #{run.run_id})")
        except (LockBusyError, OrchestratorError) as exc:
            return redirect_back(request, "/", error=str(exc))

    @app.post("/actions/subtasks/{jira_key}/requeue")
    async def action_requeue_subtask(request: Request, jira_key: str):
        svc: AdminService = request.app.state.admin_service
        try:
            svc.requeue_subtask(jira_key, actor(request))
            return redirect_back(request, f"/subtasks/{jira_key}", notice=f"{jira_key} requeued")
        except OrchestratorError as exc:
            return redirect_back(request, f"/subtasks/{jira_key}", error=str(exc))

    @app.post("/actions/subtasks/{jira_key}/preview/stop")
    async def action_stop_subtask_preview(request: Request, jira_key: str):
        svc: AdminService = request.app.state.admin_service
        try:
            svc.stop_subtask_preview(jira_key, actor(request))
            return redirect_back(request, f"/subtasks/{jira_key}", notice=f"{jira_key} preview stopped")
        except OrchestratorError as exc:
            return redirect_back(request, f"/subtasks/{jira_key}", error=str(exc))

    @app.post("/actions/tickets/{jira_key}/clear-defer")
    async def action_clear_ticket_defer(request: Request, jira_key: str):
        svc: AdminService = request.app.state.admin_service
        svc.clear_ticket_defer(jira_key, actor(request))
        return redirect_back(request, f"/parents/{jira_key}", notice=f"{jira_key} defer cleared")

    @app.post("/actions/subtasks/{jira_key}/clear-defer")
    async def action_clear_subtask_defer(request: Request, jira_key: str):
        svc: AdminService = request.app.state.admin_service
        svc.clear_subtask_defer(jira_key, actor(request))
        return redirect_back(request, f"/subtasks/{jira_key}", notice=f"{jira_key} defer cleared")

    @app.post("/actions/cooldowns/{provider}/clear")
    async def action_clear_cooldown(request: Request, provider: str):
        svc: AdminService = request.app.state.admin_service
        svc.clear_provider_cooldown(provider, actor(request))
        return redirect_back(request, "/settings", notice=f"{provider} cooldown cleared")

    @app.post("/actions/recover-stale")
    async def action_recover_stale(request: Request):
        svc: AdminService = request.app.state.admin_service
        try:
            count = svc.recover_stale_running(actor(request))
            return redirect_back(request, "/", notice=f"Recovered {count} stale running subtasks")
        except OrchestratorError as exc:
            return redirect_back(request, "/", error=str(exc))

    @app.post("/actions/pr-reviews/backfill")
    async def action_backfill_reviews(request: Request):
        svc: AdminService = request.app.state.admin_service
        try:
            posted = svc.backfill_pr_reviews(actor(request))
            return redirect_back(request, "/runs", notice=f"Posted {posted} PR reviews")
        except OrchestratorError as exc:
            return redirect_back(request, "/runs", error=str(exc))

    @app.post("/actions/dependencies/{suggestion_id}/approve")
    async def action_approve_dependency(request: Request, suggestion_id: int):
        svc: AdminService = request.app.state.admin_service
        try:
            suggestion = svc.approve_parent_dependency_suggestion(suggestion_id, actor(request))
            return redirect_back(
                request,
                "/requests",
                notice=f"{suggestion.blocked_issue} -> {suggestion.blocking_issue} dependency 적용 완료",
            )
        except OrchestratorError as exc:
            return redirect_back(request, "/requests", error=str(exc))

    @app.post("/actions/dependencies/{suggestion_id}/reject")
    async def action_reject_dependency(request: Request, suggestion_id: int):
        svc: AdminService = request.app.state.admin_service
        try:
            suggestion = svc.reject_parent_dependency_suggestion(suggestion_id, actor(request))
            return redirect_back(
                request,
                "/requests",
                notice=f"{suggestion.blocked_issue} -> {suggestion.blocking_issue} dependency 제안을 거절했습니다",
            )
        except OrchestratorError as exc:
            return redirect_back(request, "/requests", error=str(exc))

    @app.post("/actions/suggestions/{suggestion_id}/acknowledge")
    async def action_acknowledge_suggestion(request: Request, suggestion_id: int):
        svc: AdminService = request.app.state.admin_service
        try:
            suggestion = svc.acknowledge_operator_suggestion(suggestion_id, actor(request))
            return redirect_back(
                request,
                "/requests",
                notice=f"{suggestion.subtask_key} 제안 사항을 확인 완료로 처리했습니다",
            )
        except OrchestratorError as exc:
            return redirect_back(request, "/requests", error=str(exc))

    @app.post("/actions/suggestions/{suggestion_id}/respond")
    async def action_respond_suggestion(request: Request, suggestion_id: int):
        svc: AdminService = request.app.state.admin_service
        form = await request.form()
        response_text = str(form.get("response") or "")
        try:
            suggestion = svc.respond_to_operator_suggestion(suggestion_id, response_text, actor(request))
            return redirect_back(
                request,
                "/requests",
                notice=f"{suggestion.subtask_key} 제안 사항에 대한 처리 지시를 에이전트 재작업 입력으로 전달했습니다",
            )
        except OrchestratorError as exc:
            return redirect_back(request, "/requests", error=str(exc))

    @app.post("/actions/suggestions/{suggestion_id}/handoff/start")
    async def action_start_suggestion_handoff(request: Request, suggestion_id: int):
        svc: AdminService = request.app.state.admin_service
        try:
            handoff = svc.start_manual_handoff_for_operator_suggestion(suggestion_id, actor(request))
            return RedirectResponse(
                url=f"/handoffs/{handoff.handoff_id}?notice={quote_plus(f'{handoff.subtask_key} 수동 개입 세션을 시작했습니다')}",
                status_code=303,
            )
        except OrchestratorError as exc:
            return redirect_back(request, "/requests", error=str(exc))

    @app.post("/actions/maintenance/{request_id}/apply")
    async def action_apply_maintenance_request(request: Request, request_id: int):
        svc: AdminService = request.app.state.admin_service
        try:
            maintenance = svc.apply_maintenance_request(request_id, actor(request))
            return redirect_back(
                request,
                "/requests",
                notice=f"유지보수 패치 #{maintenance.request_id}를 적용했습니다. GUI 재시작이 필요할 수 있습니다.",
            )
        except OrchestratorError as exc:
            return redirect_back(request, "/requests", error=str(exc))

    @app.post("/actions/maintenance/{request_id}/reject")
    async def action_reject_maintenance_request(request: Request, request_id: int):
        svc: AdminService = request.app.state.admin_service
        try:
            maintenance = svc.reject_maintenance_request(request_id, actor(request))
            return redirect_back(
                request,
                "/requests",
                notice=f"유지보수 패치 #{maintenance.request_id}를 거절했습니다.",
            )
        except OrchestratorError as exc:
            return redirect_back(request, "/requests", error=str(exc))

    @app.post("/actions/subtasks/{jira_key}/pr-handoff/start")
    async def action_start_pull_request_handoff(request: Request, jira_key: str):
        svc: AdminService = request.app.state.admin_service
        try:
            handoff = svc.start_manual_handoff_for_pull_request(jira_key, actor(request))
            return RedirectResponse(
                url=f"/handoffs/{handoff.handoff_id}?notice={quote_plus(f'{handoff.subtask_key} PR 대화 세션을 시작했습니다')}",
                status_code=303,
            )
        except OrchestratorError as exc:
            return redirect_back(request, "/requests", error=str(exc))

    @app.post("/actions/sensitive-outputs/{request_id}/handoff/start")
    async def action_start_sensitive_output_handoff(request: Request, request_id: int):
        svc: AdminService = request.app.state.admin_service
        try:
            handoff = svc.start_manual_handoff_for_sensitive_output_request(request_id, actor(request))
            return RedirectResponse(
                url=f"/handoffs/{handoff.handoff_id}?notice={quote_plus(f'{handoff.subtask_key} 민감 산출물 대화 세션을 시작했습니다')}",
                status_code=303,
            )
        except OrchestratorError as exc:
            return redirect_back(request, "/requests", error=str(exc))

    @app.post("/actions/handoffs/{handoff_id}/resume-ai")
    async def action_resume_manual_handoff(request: Request, handoff_id: int):
        svc: AdminService = request.app.state.admin_service
        form = await request.form()
        response_text = str(form.get("response") or "")
        try:
            handoff = svc.resume_manual_handoff_to_ai(handoff_id, response_text, actor(request))
            return redirect_back(request, "/requests", notice=f"{handoff.subtask_key} 수동 개입 세션을 종료하고 AI 재작업 큐로 넘겼습니다")
        except OrchestratorError as exc:
            return redirect_back(request, f"/handoffs/{handoff_id}", error=str(exc))

    @app.post("/actions/handoffs/{handoff_id}/complete-manual")
    async def action_complete_manual_handoff(request: Request, handoff_id: int):
        svc: AdminService = request.app.state.admin_service
        try:
            handoff = svc.complete_manual_handoff(handoff_id, actor(request))
            return redirect_back(request, "/requests", notice=f"{handoff.subtask_key} 수동 개입 세션을 마치고 자동 진행을 다시 허용했습니다")
        except OrchestratorError as exc:
            return redirect_back(request, f"/handoffs/{handoff_id}", error=str(exc))

    @app.post("/actions/handoffs/{handoff_id}/return-suggestion")
    async def action_return_manual_handoff_to_suggestion(request: Request, handoff_id: int):
        svc: AdminService = request.app.state.admin_service
        try:
            handoff = svc.return_manual_handoff_to_suggestion(handoff_id, actor(request))
            return redirect_back(request, "/requests", notice=f"{handoff.subtask_key} 수동 개입 세션을 제안 사항으로 되돌렸습니다")
        except OrchestratorError as exc:
            return redirect_back(request, f"/handoffs/{handoff_id}", error=str(exc))

    @app.post("/actions/handoffs/{handoff_id}/complete-suggestion")
    async def action_complete_manual_handoff_suggestion(request: Request, handoff_id: int):
        svc: AdminService = request.app.state.admin_service
        try:
            handoff = svc.complete_manual_handoff_suggestion(handoff_id, actor(request))
            return redirect_back(request, "/requests", notice=f"{handoff.subtask_key} 제안 사항을 완료 처리하고 수동 개입 세션을 닫았습니다")
        except OrchestratorError as exc:
            return redirect_back(request, f"/handoffs/{handoff_id}", error=str(exc))

    @app.post("/actions/handoffs/{handoff_id}/return-sensitive-output")
    async def action_return_manual_handoff_to_sensitive_output(request: Request, handoff_id: int):
        svc: AdminService = request.app.state.admin_service
        try:
            handoff = svc.return_manual_handoff_to_sensitive_output_request(handoff_id, actor(request))
            return redirect_back(request, "/requests", notice=f"{handoff.subtask_key} 민감 산출물 승인 요청으로 되돌렸습니다")
        except OrchestratorError as exc:
            return redirect_back(request, f"/handoffs/{handoff_id}", error=str(exc))

    @app.post("/actions/sensitive-outputs/{request_id}/approve")
    async def action_approve_sensitive_output(request: Request, request_id: int):
        svc: AdminService = request.app.state.admin_service
        try:
            draft = svc.approve_sensitive_output_request(request_id, actor(request))
            return redirect_back(
                request,
                "/requests",
                notice=f"{draft.subtask_key} 민감 초안을 {draft.target_path} 경로로 적용했습니다",
            )
        except OrchestratorError as exc:
            return redirect_back(request, "/requests", error=str(exc))

    @app.post("/actions/sensitive-outputs/{request_id}/reject")
    async def action_reject_sensitive_output(request: Request, request_id: int):
        svc: AdminService = request.app.state.admin_service
        try:
            draft = svc.reject_sensitive_output_request(request_id, actor(request))
            return redirect_back(
                request,
                "/requests",
                notice=f"{draft.subtask_key} 민감 초안 적용 요청을 거절했습니다",
            )
        except OrchestratorError as exc:
            return redirect_back(request, "/requests", error=str(exc))

    @app.post("/actions/sensitive-outputs/{request_id}/mark-merged")
    async def action_mark_sensitive_output_merged(request: Request, request_id: int):
        svc: AdminService = request.app.state.admin_service
        try:
            draft = svc.mark_sensitive_output_request_merged(request_id, actor(request))
            return redirect_back(
                request,
                "/requests",
                notice=f"{draft.subtask_key} 민감 산출물 수동 병합을 완료 처리했습니다",
            )
        except OrchestratorError as exc:
            return redirect_back(request, "/requests", error=str(exc))

    @app.post("/actions/ai/{provider}/probe")
    async def action_probe_ai_usage(request: Request, provider: str):
        svc: AdminService = request.app.state.admin_service
        try:
            probe = svc.probe_ai_usage(provider, actor(request))
            if probe.status == "success":
                notice = f"{provider} 사용량/상태 확인 완료"
            elif probe.status == "timed_out":
                notice = f"{provider} 사용량/상태 확인은 timeout으로 부분 결과만 캡처했습니다"
            else:
                notice = f"{provider} 사용량/상태 확인 결과를 캡처했지만 명령은 실패로 종료되었습니다"
            return redirect_back(request, "/", notice=notice)
        except OrchestratorError as exc:
            return redirect_back(request, "/", error=str(exc))

    @app.post("/actions/settings")
    async def action_settings(
        request: Request,
        planner_enabled: str = Form("false"),
        worker_enabled: str = Form("false"),
        max_subtasks_per_run: str = Form(""),
        worker_provider_priority: str = Form(""),
        claude_model: str = Form(""),
        claude_effort: str = Form(""),
        ai_capacity_retry_hours: str = Form(""),
        stale_running_recovery_minutes: str = Form(""),
        office_secretary_autonomy: str = Form("draft"),
        office_secretary_profile: str = Form("advanced"),
        office_secretary_model: str = Form(""),
        office_secretary_reasoning_effort: str = Form("high"),
        office_secretary_timeout_seconds: str = Form(""),
        office_secretary_manager_timeout_seconds: str = Form(""),
        codex_service_tier: str = Form("fast"),
        codex_exec_timeout_seconds: str = Form(""),
        codex_image_exec_timeout_seconds: str = Form(""),
        gemini_cli_timeout_seconds: str = Form(""),
        gemini_pr_review_timeout_seconds: str = Form(""),
        jira_parent_jql: str = Form(""),
        display_timezone: str = Form("UTC"),
    ):
        svc: AdminService = request.app.state.admin_service
        payload = {
            "PLANNER_ENABLED": planner_enabled,
            "WORKER_ENABLED": worker_enabled,
            "MAX_SUBTASKS_PER_RUN": max_subtasks_per_run,
            "WORKER_PROVIDER_PRIORITY": worker_provider_priority,
            "CLAUDE_MODEL": claude_model,
            "CLAUDE_EXTRA_ARGS": f"--effort,{claude_effort}" if claude_effort else "",
            "AI_CAPACITY_RETRY_HOURS": ai_capacity_retry_hours,
            "STALE_RUNNING_RECOVERY_MINUTES": stale_running_recovery_minutes,
            "OFFICE_SECRETARY_AUTONOMY": office_secretary_autonomy,
            "OFFICE_SECRETARY_PROFILE": office_secretary_profile,
            "OFFICE_SECRETARY_MODEL": office_secretary_model,
            "OFFICE_SECRETARY_REASONING_EFFORT": office_secretary_reasoning_effort,
            "OFFICE_SECRETARY_TIMEOUT_SECONDS": office_secretary_timeout_seconds,
            "OFFICE_SECRETARY_MANAGER_TIMEOUT_SECONDS": office_secretary_manager_timeout_seconds,
            "CODEX_SERVICE_TIER": codex_service_tier,
            "CODEX_EXEC_TIMEOUT_SECONDS": codex_exec_timeout_seconds,
            "CODEX_IMAGE_EXEC_TIMEOUT_SECONDS": codex_image_exec_timeout_seconds,
            "GEMINI_CLI_TIMEOUT_SECONDS": gemini_cli_timeout_seconds,
            "GEMINI_PR_REVIEW_TIMEOUT_SECONDS": gemini_pr_review_timeout_seconds,
            "JIRA_PARENT_JQL": jira_parent_jql,
            "DISPLAY_TIMEZONE": display_timezone,
        }
        try:
            svc.update_runtime_overrides(payload, actor(request))
            return redirect_back(request, "/settings", notice="Runtime overrides updated")
        except (ValueError, OrchestratorError) as exc:
            return redirect_back(request, "/settings", error=str(exc))

    @app.post("/actions/scheduler/enable")
    async def action_scheduler_enable(request: Request):
        svc: AdminService = request.app.state.admin_service
        try:
            result = svc.gui_scheduler_schedule(svc.gui_scheduler_interval_minutes(), actor(request))
            return redirect_back(request, "/settings", notice=f"GUI scheduler enabled ({result['interval_minutes']}분 간격)")
        except OrchestratorError as exc:
            return redirect_back(request, "/settings", error=str(exc))

    @app.post("/actions/scheduler/schedule")
    async def action_scheduler_schedule(request: Request, interval_minutes: str = Form("")):
        svc: AdminService = request.app.state.admin_service
        try:
            interval_value = int(interval_minutes)
            svc.gui_scheduler_schedule(interval_value, actor(request))
            return redirect_back(request, "/", notice=f"{interval_value}분 간격 GUI 종속 자동 실행을 시작하거나 갱신했습니다")
        except (ValueError, OrchestratorError) as exc:
            return redirect_back(request, "/", error=str(exc))

    @app.post("/actions/scheduler/disable")
    async def action_scheduler_disable(request: Request):
        svc: AdminService = request.app.state.admin_service
        try:
            svc.gui_scheduler_disable(actor(request))
            return redirect_back(request, "/settings", notice="GUI scheduler disabled")
        except OrchestratorError as exc:
            return redirect_back(request, "/settings", error=str(exc))

    @app.post("/actions/scheduler/run-now")
    async def action_scheduler_run_now(request: Request):
        svc: AdminService = request.app.state.admin_service
        try:
            result = svc.gui_scheduler_kickstart(actor(request))
            return redirect_back(request, "/settings", notice=f"run-once started (run #{result['started_run_id']})")
        except OrchestratorError as exc:
            return redirect_back(request, "/settings", error=str(exc))

    return app


def main(host: str = "127.0.0.1", port: int = 8765) -> None:
    _set_gui_restart_argv(host, port)
    uvicorn.run(create_app(), host=host, port=port)


if __name__ == "__main__":
    main()
