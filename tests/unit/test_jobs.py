import json
import threading
import time
from pathlib import Path

import pytest

from gimp_mcp.jobs import BackgroundJobRunner, JobManager, JobQueueFull, public_job_view


def _wait_for(predicate, timeout=3.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def test_job_lifecycle_and_recovery(tmp_path: Path):
    jobs = JobManager(tmp_path)
    job = jobs.create("draw a bear", "triforce", "model-x")
    assert job.status == "queued"
    jobs.start(job)
    jobs.pause(job.job_id)
    assert job.status == "paused"

    recovered = JobManager(tmp_path).get(job.job_id)
    assert recovered.status == "paused"
    assert recovered.prompt == "draw a bear"

    jobs.resume(job.job_id)
    # Resume now means queued for the background worker, not falsely running.
    assert job.status == "queued"
    jobs.cancel(job.job_id)
    assert job.status == "cancelled"
    assert json.loads((tmp_path / f"{job.job_id}.json").read_text())["status"] == "cancelled"


def test_background_runner_returns_immediately_and_deduplicates(tmp_path: Path):
    jobs = JobManager(tmp_path)
    job = jobs.create("slow render", "triforce", "model-x")
    runner = BackgroundJobRunner(jobs, max_queue=2)
    started = threading.Event()
    release = threading.Event()
    calls = []

    def work():
        calls.append(job.job_id)
        jobs.start(job)
        started.set()
        assert release.wait(3)
        jobs.update(job, status="completed", progress=100.0, finished_at=time.time())

    before = time.monotonic()
    first = runner.submit(job.job_id, work)
    elapsed = time.monotonic() - before
    assert elapsed < 0.5
    assert first == {"accepted": True, "duplicate": False, "state": "queued", "queue_position": 1}
    assert started.wait(2)

    duplicate = runner.submit(job.job_id, work)
    assert duplicate["duplicate"] is True
    assert duplicate["state"] == "running"

    release.set()
    assert _wait_for(lambda: job.status == "completed")
    assert calls == [job.job_id]


def test_background_runner_queue_is_bounded(tmp_path: Path):
    jobs = JobManager(tmp_path)
    runner = BackgroundJobRunner(jobs, max_queue=1)
    first = jobs.create("first", "triforce", "m")
    second = jobs.create("second", "triforce", "m")
    third = jobs.create("third", "triforce", "m")
    started = threading.Event()
    release = threading.Event()

    def blocker():
        started.set()
        assert release.wait(3)
        jobs.update(first, status="completed", finished_at=time.time())

    runner.submit(first.job_id, blocker)
    assert started.wait(2)
    assert runner.submit(second.job_id, lambda: jobs.update(second, status="completed"))["queue_position"] == 1
    with pytest.raises(JobQueueFull):
        runner.submit(third.job_id, lambda: None)
    release.set()
    assert _wait_for(lambda: second.status == "completed")


def test_cancelled_queued_job_never_executes(tmp_path: Path):
    jobs = JobManager(tmp_path)
    runner = BackgroundJobRunner(jobs, max_queue=4)
    first = jobs.create("first", "triforce", "m")
    cancelled = jobs.create("cancel me", "triforce", "m")
    sentinel = jobs.create("sentinel", "triforce", "m")
    started = threading.Event()
    release = threading.Event()
    executed = []

    def blocker():
        started.set()
        assert release.wait(3)
        jobs.update(first, status="completed", finished_at=time.time())

    runner.submit(first.job_id, blocker)
    assert started.wait(2)
    runner.submit(cancelled.job_id, lambda: executed.append(cancelled.job_id))
    jobs.cancel(cancelled.job_id)
    runner.submit(sentinel.job_id, lambda: jobs.update(sentinel, status="completed", finished_at=time.time()))
    release.set()

    assert _wait_for(lambda: sentinel.status == "completed")
    assert executed == []
    assert cancelled.status == "cancelled"
    assert cancelled.error_code == "JOB_CANCELLED"


def test_background_failure_is_persisted(tmp_path: Path):
    jobs = JobManager(tmp_path)
    runner = BackgroundJobRunner(jobs)
    job = jobs.create("boom", "triforce", "m")

    def fail():
        jobs.start(job)
        raise RuntimeError("render exploded")

    runner.submit(job.job_id, fail)
    assert _wait_for(lambda: job.status == "failed")
    assert job.error_code == "JOB_EXECUTION_FAILED"
    assert "render exploded" in (job.error or "")
    assert JobManager(tmp_path).get(job.job_id).status == "failed"


def test_poster_job_idempotency_and_public_view_redaction(tmp_path: Path):
    jobs = JobManager(tmp_path)
    recipe = {"title": "Brumo", "output_dir": "/private/host/posters", "overwrite": False}
    job = jobs.create_poster(recipe, client_request_id="poster-1")
    again = jobs.create_poster(recipe, client_request_id="poster-1")
    assert again.job_id == job.job_id
    assert job.kind == "poster"

    jobs.update(
        job,
        status="completed",
        output_xcf="/private/host/posters/brumo.xcf",
        result={
            "ok": True,
            "token": "must-not-leak",
            "completed": [{"exports": [{"output": "/private/host/posters/brumo.png", "sha256": "abc"}]}],
        },
    )
    view = public_job_view(job, include_result=True)
    rendered = json.dumps(view)
    assert "payload" not in view
    assert "/private/host" not in rendered
    assert "must-not-leak" not in rendered
    assert view["output_xcf"] == "brumo.xcf"
    assert view["result"]["completed"][0]["exports"][0]["output"] == "brumo.png"
    assert view["result"]["token"] == "[redacted]"


def test_recovery_keeps_queued_but_parks_running(tmp_path: Path):
    queued = {
        "job_id": "queued-old",
        "prompt": "queued",
        "provider": "triforce",
        "model": "m",
        "status": "queued",
    }
    running = {**queued, "job_id": "running-old", "prompt": "running", "status": "running"}
    (tmp_path / "queued-old.json").write_text(json.dumps(queued))
    (tmp_path / "running-old.json").write_text(json.dumps(running))

    recovered = JobManager(tmp_path)
    assert recovered.get("queued-old").status == "queued"
    parked = recovered.get("running-old")
    assert parked.status == "paused"
    assert parked.error_code == "RECOVERED_AFTER_RESTART"
    assert parked.kind == "artwork"
