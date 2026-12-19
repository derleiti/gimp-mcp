from __future__ import annotations

import json
import queue
import re
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Callable

FINAL_STATES = {"completed", "failed", "cancelled"}
VALID_STATES = {
    "queued", "initializing", "planning", "running", "rendering_preview", "reviewing",
    "paused", "stalled", "completed", "failed", "cancelled",
}
JOB_KINDS = {"artwork", "poster"}
_SECRET_KEYS = {"token", "secret", "password", "authorization", "api_key", "apikey"}
_PATH_KEYS = {
    "path", "output", "output_path", "output_xcf", "output_image",
    "editable_path", "preview_path", "file_path", "output_dir",
}
_ABSOLUTE_PATH = re.compile(r"(?<![\w.-])/(?:[^\s\"']+/)+[^\s\"']*")


class JobQueueFull(RuntimeError):
    """Raised when the bounded background-job queue has no free slot."""


@dataclass(slots=True)
class ArtworkJob:
    job_id: str
    prompt: str
    provider: str
    model: str
    mode: str = "auto"
    session_id: str | None = None
    followups: list[str] = field(default_factory=list)
    status: str = "queued"
    current_step: int = 0
    progress: float = 0.0
    started_at: float | None = None
    finished_at: float | None = None
    error: str | None = None
    output_xcf: str | None = None
    output_image: str | None = None
    plan: dict[str, Any] | None = None
    batch_number: int = 0
    total_steps: int = 0
    successful_mutations: int = 0
    last_activity_at: float | None = None
    last_progress_at: float | None = None
    last_progress_signature: str | None = None
    vision_notes: list[dict[str, Any]] = field(default_factory=list)
    # Slice 1: one persistent job record also carries deterministic poster
    # renders. Defaults keep job JSON written by older versions readable.
    kind: str = "artwork"
    payload: dict[str, Any] = field(default_factory=dict)
    result: dict[str, Any] | None = None
    client_request_id: str | None = None
    queued_at: float | None = None
    updated_at: float | None = None
    error_code: str | None = None


def _sanitize_public(value: Any, key: str = "") -> Any:
    """Return a client-safe copy: no secrets and no host filesystem paths."""
    lowered = key.lower()
    if lowered in _SECRET_KEYS or lowered.endswith("_token") or lowered.endswith("_secret"):
        return "[redacted]"
    if isinstance(value, dict):
        return {str(k): _sanitize_public(v, str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [_sanitize_public(item, key) for item in value]
    if isinstance(value, tuple):
        return [_sanitize_public(item, key) for item in value]
    if isinstance(value, str):
        if lowered in _PATH_KEYS and value:
            return Path(value).name
        return _ABSOLUTE_PATH.sub(lambda match: Path(match.group(0)).name, value)
    return value


def public_job_view(job: ArtworkJob, *, include_result: bool = False) -> dict[str, Any]:
    """Serialize a job for MCP clients without leaking host paths/secrets.

    The persisted record keeps the full internal state. Clients only need
    identity, progress, terminal error/result summaries and file basenames;
    previews are fetched through the bounded wrapper_preview_get tool.
    """
    data = asdict(job)
    if not include_result:
        data.pop("result", None)
    # The recipe/payload can contain an output directory. It is execution
    # input, not status information, so do not echo it back to clients.
    data.pop("payload", None)
    return _sanitize_public(data)


class JobManager:
    """Persistent job state with cooperative pause/cancel controls."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self._jobs: dict[str, ArtworkJob] = {}
        self._lock = threading.RLock()
        self._pause_events: dict[str, threading.Event] = {}
        self._cancel_events: dict[str, threading.Event] = {}
        self._recover()

    def _path(self, job_id: str) -> Path:
        return self.root / f"{job_id}.json"

    def _persist(self, job: ArtworkJob) -> None:
        job.updated_at = time.time()
        path = self._path(job.job_id)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(asdict(job), ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)

    def _recover(self) -> None:
        known = {item.name for item in fields(ArtworkJob)}
        for path in self.root.glob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    continue
                # Ignore fields from a newer version instead of losing the
                # whole job record during a downgrade/restart.
                job = ArtworkJob(**{k: v for k, v in data.items() if k in known})
                if job.status not in VALID_STATES or job.kind not in JOB_KINDS:
                    continue
                if job.status not in FINAL_STATES and job.status != "queued":
                    # A worker cannot survive a process restart. Never rerun
                    # side-effecting work silently: park it for an explicit
                    # artwork_job_start/artwork_job_resume decision.
                    job.status = "paused"
                    job.error = "Recovered after application restart; explicit start required"
                    job.error_code = "RECOVERED_AFTER_RESTART"
                self._jobs[job.job_id] = job
                self._pause_events[job.job_id] = threading.Event()
                self._cancel_events[job.job_id] = threading.Event()
                if job.status == "paused":
                    self._pause_events[job.job_id].set()
                    self._persist(job)
            except Exception:
                continue

    def _find_client_request(self, client_request_id: str | None) -> ArtworkJob | None:
        if not client_request_id:
            return None
        for job in self._jobs.values():
            if job.client_request_id == client_request_id:
                return job
        return None

    @staticmethod
    def _validate_client_request_id(value: str | None) -> str | None:
        if value is None:
            return None
        value = str(value).strip()
        if not value or len(value) > 128 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]*", value):
            raise ValueError("client_request_id must be 1-128 chars of [A-Za-z0-9._:-]")
        return value

    def create(
        self,
        prompt: str,
        provider: str,
        model: str,
        mode: str = "auto",
        session_id: str | None = None,
        *,
        kind: str = "artwork",
        payload: dict[str, Any] | None = None,
        client_request_id: str | None = None,
    ) -> ArtworkJob:
        prompt = prompt.strip()
        if not prompt:
            raise ValueError("prompt must not be empty")
        if mode not in {"auto", "live", "batch"}:
            raise ValueError("mode must be auto, live or batch")
        if kind not in JOB_KINDS:
            raise ValueError(f"kind must be one of {sorted(JOB_KINDS)}")
        client_request_id = self._validate_client_request_id(client_request_id)
        with self._lock:
            existing = self._find_client_request(client_request_id)
            if existing is not None:
                if existing.kind != kind:
                    raise ValueError("client_request_id already belongs to a different job kind")
                return existing
            now = time.time()
            job = ArtworkJob(
                uuid.uuid4().hex,
                prompt,
                provider.strip(),
                model.strip(),
                mode,
                session_id,
                kind=kind,
                payload=dict(payload or {}),
                client_request_id=client_request_id,
                queued_at=now,
                updated_at=now,
            )
            self._jobs[job.job_id] = job
            self._pause_events[job.job_id] = threading.Event()
            self._cancel_events[job.job_id] = threading.Event()
            self._persist(job)
        return job

    def create_poster(
        self,
        recipe: dict[str, Any],
        *,
        client_request_id: str | None = None,
    ) -> ArtworkJob:
        title = str(recipe.get("title") or "Poster Factory").strip() or "Poster Factory"
        return self.create(
            f"Poster Factory: {title}",
            "poster-factory",
            "",
            "batch",
            kind="poster",
            payload={"recipe": dict(recipe)},
            client_request_id=client_request_id,
        )

    def get(self, job_id: str) -> ArtworkJob:
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        return job

    def list(self) -> list[ArtworkJob]:
        with self._lock:
            return sorted(
                self._jobs.values(),
                key=lambda x: x.queued_at or x.started_at or x.updated_at or 0,
                reverse=True,
            )

    def update(self, job: ArtworkJob, **changes: Any) -> ArtworkJob:
        with self._lock:
            for key, value in changes.items():
                if key == "status" and value not in VALID_STATES:
                    raise ValueError(f"invalid job status: {value}")
                if key == "kind" and value not in JOB_KINDS:
                    raise ValueError(f"invalid job kind: {value}")
                if not hasattr(job, key):
                    raise AttributeError(key)
                setattr(job, key, value)
            self._persist(job)
        return job

    def add_followup(self, job: ArtworkJob, prompt: str) -> None:
        text = prompt.strip()
        if text:
            with self._lock:
                job.followups.append(text)
                self._persist(job)

    def start(self, job: ArtworkJob) -> None:
        self._cancel_events[job.job_id].clear()
        self._pause_events[job.job_id].clear()
        now = time.time()
        self.update(
            job,
            status="initializing",
            started_at=job.started_at or now,
            finished_at=None,
            error=None,
            error_code=None,
            last_activity_at=now,
            last_progress_at=job.last_progress_at or now,
        )

    def queue(self, job: ArtworkJob) -> ArtworkJob:
        """Mark a job queued for the background worker without starting it."""
        self._cancel_events[job.job_id].clear()
        self._pause_events[job.job_id].clear()
        now = time.time()
        return self.update(
            job,
            status="queued",
            queued_at=now,
            finished_at=None,
            error=None,
            error_code=None,
            last_activity_at=now,
        )

    def pause(self, job_id: str) -> ArtworkJob:
        job = self.get(job_id)
        if job.status not in FINAL_STATES:
            self._pause_events[job_id].set()
            self.update(job, status="paused")
        return job

    def resume(self, job_id: str) -> ArtworkJob:
        job = self.get(job_id)
        if job.status == "paused":
            self._pause_events[job_id].clear()
            self.update(job, status="queued", queued_at=time.time(), error=None, error_code=None)
        return job

    def cancel(self, job_id: str) -> ArtworkJob:
        job = self.get(job_id)
        self._cancel_events[job_id].set()
        self._pause_events[job_id].clear()
        if job.status not in FINAL_STATES:
            self.update(
                job,
                status="cancelled",
                finished_at=time.time(),
                error="Job cancelled",
                error_code="JOB_CANCELLED",
            )
        return job

    def checkpoint(self, job_id: str) -> None:
        if self._cancel_events[job_id].is_set():
            raise InterruptedError("job cancelled")
        while self._pause_events[job_id].is_set():
            if self._cancel_events[job_id].wait(0.1):
                raise InterruptedError("job cancelled")
            time.sleep(0.05)


class BackgroundJobRunner:
    """One bounded worker queue for long-running GIMP jobs.

    GIMP renders are serialized deliberately: parallel renders against the
    same host/session are a resource and correctness hazard. ``submit``
    returns immediately; clients poll the persistent job state. Duplicate
    submission of a queued/running job is idempotent and never starts a
    second execution.
    """

    def __init__(self, jobs: JobManager, *, max_queue: int = 8) -> None:
        if max_queue < 1:
            raise ValueError("max_queue must be at least 1")
        self.jobs = jobs
        self.max_queue = max_queue
        self._queue: queue.Queue[tuple[str, Callable[[], Any]]] = queue.Queue()
        self._lock = threading.Lock()
        self._queued_ids: list[str] = []
        self._active_id: str | None = None
        self._thread: threading.Thread | None = None

    def _ensure_worker(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(
                target=self._worker,
                name="gimp-mcp-job-worker",
                daemon=True,
            )
            self._thread.start()

    def submit(self, job_id: str, work: Callable[[], Any]) -> dict[str, Any]:
        with self._lock:
            if job_id == self._active_id:
                return {"accepted": True, "duplicate": True, "state": "running", "queue_position": 0}
            if job_id in self._queued_ids:
                return {
                    "accepted": True,
                    "duplicate": True,
                    "state": "queued",
                    "queue_position": self._queued_ids.index(job_id) + 1,
                }
            if len(self._queued_ids) >= self.max_queue:
                raise JobQueueFull(f"job queue is full ({self.max_queue} waiting jobs)")
            self._queued_ids.append(job_id)
            position = len(self._queued_ids)
            self._queue.put((job_id, work))
            self._ensure_worker()
            return {
                "accepted": True,
                "duplicate": False,
                "state": "queued",
                "queue_position": position,
            }

    def snapshot(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            if job_id == self._active_id:
                return {"state": "running", "queue_position": 0}
            if job_id in self._queued_ids:
                return {"state": "queued", "queue_position": self._queued_ids.index(job_id) + 1}
            return {"state": "not_queued", "queue_position": None}

    def _worker(self) -> None:
        while True:
            job_id, work = self._queue.get()
            try:
                with self._lock:
                    if job_id in self._queued_ids:
                        self._queued_ids.remove(job_id)
                    self._active_id = job_id
                try:
                    job = self.jobs.get(job_id)
                except KeyError:
                    continue
                # Cancel/pause can land after queueing but before pickup.
                # Cancelled work must never execute; paused work waits for
                # an explicit resume/start submission.
                if job.status in FINAL_STATES or job.status == "paused":
                    continue
                try:
                    work()
                except InterruptedError:
                    self.jobs.cancel(job_id)
                except Exception as exc:  # worker must survive one bad job
                    try:
                        current = self.jobs.get(job_id)
                        if current.status not in FINAL_STATES:
                            self.jobs.update(
                                current,
                                status="failed",
                                finished_at=time.time(),
                                error=str(exc)[:2000],
                                error_code="JOB_EXECUTION_FAILED",
                            )
                    except Exception:
                        pass
            finally:
                with self._lock:
                    if self._active_id == job_id:
                        self._active_id = None
                self._queue.task_done()
