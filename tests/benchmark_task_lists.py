"""Opt-in list timings: python -m pytest -q -s tests/benchmark_task_lists.py.

Run this file on its own. The regular suite should not compete for disk time.
No network server, real tasks, model calls or fixed timing cutoffs.
"""
from __future__ import annotations

import platform
from pathlib import Path
from statistics import median
from time import perf_counter

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.core import job_store, task_steps
from backend.core.local_request_scope import LOCAL_OWNER_ID
from backend.routers import local_agent, local_jobs


def test_task_list_timings(test_runtime_root, monkeypatch):
    # tests/conftest.py pins all three readers and both writers to this database.
    assert Path(job_store.DEFAULT_DB_PATH).resolve().parent == test_runtime_root.resolve()
    assert not job_store.list_job_states(client_id=LOCAL_OWNER_ID)
    monkeypatch.setenv("FLUENTFLOW_ACCESS_TOKEN", "list-fixture")
    count = 300
    steps = [(name, i) for i, name in enumerate(task_steps.ORDER)]
    segments = [{"start": i, "end": i + 1, "text": "A sample sentence."} for i in range(200)]
    since = "2026-01-01T00:00:01+00:00"
    with monkeypatch.context() as clock:
        clock.setattr(job_store, "_now_iso", lambda: "2026-01-01T00:00:00+00:00")
        for i in range(count):
            if i == count - 1:
                clock.setattr(job_store, "_now_iso", lambda: since)
            task_id = f"sample-{i}"
            job_store.upsert_job(
                task_id=task_id, client_id=LOCAL_OWNER_ID, status="completed", stage="done",
                source_filename=f"{task_id}.mp4", summary_status="completed",
                result={"summary_markdown": f"# {task_id}\n" + "Note. " * 100, "raw_segments": segments},
            )
            job_store.write_task_steps(task_id, steps, task_steps.DONE, finished=True)

    read = job_store.list_task_steps
    batches = []

    def timed_read(task_ids, **kwargs):
        start = perf_counter()
        rows = read(task_ids, **kwargs)
        elapsed = perf_counter() - start
        batches.append((len(rows), sum(map(len, rows.values())), elapsed))
        return rows

    monkeypatch.setattr(job_store, "list_task_steps", timed_read)
    app = FastAPI()
    app.include_router(local_jobs.router)
    app.include_router(local_agent.router)
    print(f"\n{platform.system()} {platform.release()}, Python {platform.python_version()}, {count} jobs")
    cases = [
        ("page", "/jobs", {}, "jobs", count),
        ("activity", "/jobs", {"view": "activity"}, "jobs", count),
        ("agent", "/agent/v1/tasks", {"limit": 100}, "tasks", 100),
        ("incremental", "/jobs", {"updated_since": since}, "jobs", 1),
    ]
    with TestClient(app, headers={"x-fluentflow-access-token": "list-fixture"}) as client:
        for name, path, params, key, expected in cases:
            totals, reads = [], []
            for iteration in range(8):
                batches.clear()
                start = perf_counter()
                response = client.get(path, params=params)
                elapsed = perf_counter() - start
                assert response.status_code == 200, response.text
                result = response.json()
                assert len(result[key]) == expected
                if key == "tasks":
                    assert result["has_more"]
                if name == "incremental":
                    assert result[key][0]["task_id"] == f"sample-{count - 1}"
                assert [(jobs, n) for jobs, n, _ in batches] == [(count, count * len(steps))]
                if iteration:  # Warm caches once per route.
                    totals.append(elapsed * 1000)
                    reads.append(batches[0][2] * 1000)
            print(f"{name}: {expected} returned, {batches[0][1]} steps, median of {len(totals)} "
                  f"requests: total {median(totals):.2f} ms, step read {median(reads):.2f} ms")
