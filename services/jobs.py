# jobs.py
# A small in-process job queue for slow work (NL->SQL generation takes tens of seconds on a CPU).
# Jobs run one at a time on a single worker thread: the generator is large, not thread-safe, and
# running two at once on a small machine only makes both slower.
#
# Liveness guarantees:
#   * Every job carries a per-job deadline (submit(deadline_s=...), default DEFAULT_JOB_DEADLINE_S).
#     A watchdog thread sweeps the queue every SWEEP_INTERVAL_S: finished jobs are expired (JOB_TTL_S),
#     queued jobs past their deadline are cancelled outright, and a running job past its deadline gets
#     its cancel flag set and is marked timed out.
#   * cancel() works for queued AND running jobs. A running job is asked to stop via job.cancel_requested;
#     long-running work should check that flag between candidates and abort.
#   * The worker thread cannot be killed; if a job's function ignores the cancel flag and never returns,
#     the job is reported as timed out immediately but the worker stays busy until the function returns.
#     All cancellation is therefore cooperative — see NL2SQLService.run(should_stop=...).
#
# Persistence:
#   * When db_path is given, every job record is written to SQLite so it survives a restart.
#   * On startup, unfinished (queued / running) jobs are recovered from SQLite and re-queued.
#   * A JobHandler per kind rebuilds the in-memory work function from stored metadata so recovered
#     jobs can actually execute again.
#   * Jobs submitted with a plain fn (no handler) are still persisted as metadata, but cannot be
#     re-executed after a restart unless a handler is registered for their kind.

import json
import sqlite3
import threading
import time
import uuid
from collections import OrderedDict, deque
from pathlib import Path
from typing import Any, Callable, Deque, Dict, Optional

JOB_TTL_S = 3600  # finished jobs are forgotten after an hour
DEFAULT_JOB_DEADLINE_S = 1800  # per-job hard deadline (queued wait + run time)
SWEEP_INTERVAL_S = 30.0  # how often the watchdog re-checks deadlines and TTLs

# Rebuilds the in-memory work function from stored metadata: (meta, owner) -> Callable[[Job], Any]
JobHandler = Callable[[Dict[str, Any], Optional[str]], Callable[["Job"], Any]]


class QueueFull(Exception):
    pass


class Job:
    def __init__(
        self,
        kind: str,
        owner: Optional[str],
        fn: Callable[["Job"], Any],
        meta: Dict[str, Any],
        deadline_s: Optional[float] = None,
        job_id: Optional[str] = None,
        created_at: Optional[float] = None,
    ):
        self.id = job_id or uuid.uuid4().hex
        self.kind, self.owner, self.fn, self.meta = kind, owner, fn, meta
        self.status = "queued"  # queued | running | done | error | cancelled
        self.phase: Optional[str] = None  # free-form progress label while running
        self.result: Any = None
        self.error: Optional[str] = None
        self.created_at = created_at if created_at is not None else time.time()
        self.started_at: Optional[float] = None
        self.finished_at: Optional[float] = None
        self.deadline_s = DEFAULT_JOB_DEADLINE_S if deadline_s is None else float(deadline_s)
        self._cancel_requested = threading.Event()
        self._finalized = False  # set once the terminal status is decided

    @property
    def finished(self) -> bool:
        return self.status in ("done", "error", "cancelled")

    @property
    def cancel_requested(self) -> bool:
        """True once cancel() was called or the job passed its deadline.

        Long-running job functions should check this between candidates and abort;
        cancellation is cooperative."""
        return self._cancel_requested.is_set()

    @property
    def deadline_at(self) -> Optional[float]:
        return self.created_at + self.deadline_s if self.deadline_s else None

    def to_db_row(self) -> tuple:
        """SQLite column values for this job, in schema order."""
        result_json: Optional[str] = None
        if self.result is not None:
            try:
                result_json = json.dumps(self.result)
            except (TypeError, ValueError):
                result_json = json.dumps(str(self.result))
        meta_json = json.dumps(self.meta)
        return (
            self.id,
            self.kind,
            self.owner,
            self.status,
            self.phase,
            result_json,
            self.error,
            self.created_at,
            self.started_at,
            self.finished_at,
            self.deadline_s,
            meta_json,
        )

    @staticmethod
    def from_db_row(row: tuple, fn: Callable[["Job"], Any]) -> "Job":
        (
            jid,
            kind,
            owner,
            status,
            phase,
            result_json,
            error,
            created_at,
            started_at,
            finished_at,
            deadline_s,
            meta_json,
        ) = row
        meta = json.loads(meta_json or "{}")
        job = Job(kind, owner, fn, meta, deadline_s=deadline_s, job_id=jid, created_at=created_at)
        job.status = status
        job.phase = phase
        job.error = error
        job.started_at = started_at
        job.finished_at = finished_at
        if result_json is not None:
            try:
                job.result = json.loads(result_json)
            except (TypeError, ValueError):
                job.result = result_json
        return job


class JobQueue:
    def __init__(
        self,
        max_pending: int = 20,
        db_path: Optional[str | Path] = None,
        handlers: Optional[Dict[str, JobHandler]] = None,
    ):
        self.max_pending = max_pending
        self.handlers: Dict[str, JobHandler] = dict(handlers or {})
        self._jobs: "OrderedDict[str, Job]" = OrderedDict()
        self._pending: Deque[Job] = deque()
        self._cond = threading.Condition()
        self._db_path = Path(db_path) if db_path else None
        self._db: Optional[sqlite3.Connection] = None

        if self._db_path is not None:
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            self._db = sqlite3.connect(str(self._db_path), check_same_thread=False)
            self._db.execute("PRAGMA journal_mode=WAL")
            self._init_db()
            self._recover()

        self._worker = threading.Thread(target=self._run, name="job-worker", daemon=True)
        self._worker.start()
        self._watchdog = threading.Thread(target=self._watch, name="job-watchdog", daemon=True)
        self._watchdog.start()

    # ------------------------------------------------------------------ registration

    def register_handler(self, kind: str, handler: JobHandler) -> None:
        """Register a handler that rebuilds the work function for a job kind from stored metadata.

        Required for restart resilience: without a handler, a recovered job cannot be re-executed."""
        self.handlers[kind] = handler

    # ------------------------------------------------------------------ submission / query

    def submit(
        self,
        kind: str,
        fn: Callable[[Job], Any],
        owner: Optional[str] = None,
        deadline_s: Optional[float] = None,
        **meta,
    ) -> Job:
        with self._cond:
            self._expire()
            if len(self._pending) >= self.max_pending:
                raise QueueFull(f"{len(self._pending)} jobs are already waiting; try again shortly.")
            job = Job(kind, owner, fn, meta, deadline_s=deadline_s)
            self._jobs[job.id] = job
            self._pending.append(job)
            if self._db is not None:
                self._db.execute(
                    "INSERT INTO jobs (id, kind, owner, status, phase, result, error, created_at, "
                    "started_at, finished_at, deadline_s, meta) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    job.to_db_row(),
                )
                self._db.commit()
            self._cond.notify()
            return job

    def get(self, job_id: str) -> Optional[Job]:
        with self._cond:
            return self._jobs.get(job_id)

    def cancel(self, job_id: str) -> bool:
        """Cancels a queued job outright, or asks a running job to stop.

        Running jobs are finalized as "cancelled" once their function returns/raises;
        they should poll job.cancel_requested between candidates."""
        with self._cond:
            job = self._jobs.get(job_id)
            if job is None or job.finished or job._finalized:
                return False
            if job.status == "queued":
                try:
                    self._pending.remove(job)
                except ValueError:
                    pass
                job.status, job.finished_at = "cancelled", time.time()
                job._finalized = True
                self._persist(job)
                return True
            job._cancel_requested.set()
            self._persist(job)
            return True

    def position(self, job: Job) -> int:
        """1-based place in the queue (0 when running or finished)."""
        with self._cond:
            try:
                return self._pending.index(job) + 1
            except ValueError:
                return 0

    def describe(self, job: Job) -> Dict[str, Any]:
        now = job.finished_at or time.time()
        return {
            "id": job.id,
            "kind": job.kind,
            "status": job.status,
            "phase": job.phase,
            "queue_position": self.position(job),
            "result": job.result,
            "error": job.error,
            "created_at": job.created_at,
            "started_at": job.started_at,
            "finished_at": job.finished_at,
            "deadline_at": job.deadline_at,
            "cancel_requested": job.cancel_requested,
            "elapsed_s": round(now - (job.started_at or job.created_at), 1),
            **job.meta,
        }

    # ------------------------------------------------------------------ persistence

    def _init_db(self) -> None:
        assert self._db is not None
        self._db.execute("""
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                owner TEXT,
                status TEXT NOT NULL DEFAULT 'queued',
                phase TEXT,
                result TEXT,
                error TEXT,
                created_at REAL NOT NULL,
                started_at REAL,
                finished_at REAL,
                deadline_s REAL,
                meta TEXT NOT NULL DEFAULT '{}'
            )
        """)
        self._db.execute("CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status)")
        self._db.execute("CREATE INDEX IF NOT EXISTS idx_jobs_owner ON jobs(owner)")
        self._db.commit()

    def _persist(self, job: Job) -> None:
        """Insert-or-replace this job's row in SQLite. Caller must hold self._cond."""
        if self._db is None:
            return
        self._db.execute(
            "INSERT INTO jobs (id, kind, owner, status, phase, result, error, created_at, "
            "started_at, finished_at, deadline_s, meta) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET kind=excluded.kind, owner=excluded.owner, "
            "status=excluded.status, phase=excluded.phase, result=excluded.result, "
            "error=excluded.error, created_at=excluded.created_at, started_at=excluded.started_at, "
            "finished_at=excluded.finished_at, deadline_s=excluded.deadline_s, meta=excluded.meta",
            job.to_db_row(),
        )
        self._db.commit()

    def _recover(self) -> None:
        """Load unfinished jobs from SQLite and re-queue them so they run after a restart."""
        assert self._db is not None
        rows = self._db.execute(
            "SELECT id, kind, owner, status, phase, result, error, created_at, started_at, "
            "finished_at, deadline_s, meta FROM jobs WHERE status NOT IN ('done','error','cancelled')"
        ).fetchall()
        for (
            jid,
            kind,
            owner,
            status,
            phase,
            result_json,
            error,
            created_at,
            started_at,
            finished_at,
            deadline_s,
            meta_json,
        ) in rows:
            meta = json.loads(meta_json or "{}")
            handler = self.handlers.get(kind)
            if handler is None:
                # Cannot re-execute this job without a handler; mark it errored.
                self._db.execute(
                    "UPDATE jobs SET status='error', error=?, finished_at=? WHERE id=?",
                    (f"no handler registered for job kind '{kind}'", time.time(), jid),
                )
                continue
            fn = handler(meta, owner)
            job = Job.from_db_row(
                (
                    jid,
                    kind,
                    owner,
                    status,
                    phase,
                    result_json,
                    error,
                    created_at,
                    started_at,
                    finished_at,
                    deadline_s,
                    meta_json,
                ),
                fn,
            )
            job.status = "queued"  # restart from queued; a previous run was interrupted
            job.phase = None
            self._jobs[jid] = job
            self._pending.append(job)
        self._db.commit()

    def _expire(self):
        """Drop finished jobs older than JOB_TTL_S. Callers must hold self._cond."""
        cutoff = time.time() - JOB_TTL_S
        for jid in [j.id for j in self._jobs.values() if j.finished and (j.finished_at or 0) < cutoff]:
            del self._jobs[jid]
            if self._db is not None:
                self._db.execute("DELETE FROM jobs WHERE id=?", (jid,))
                self._db.commit()

    def _sweep(self):
        """Watchdog pass: expire TTLs, cancel queued jobs past their deadline, and ask running jobs
        past their deadline to stop."""
        now = time.time()
        with self._cond:
            self._expire()
            for job in list(self._jobs.values()):
                deadline = job.deadline_at
                if job.finished or job._finalized or deadline is None or now < deadline:
                    continue
                if job.status == "queued":
                    try:
                        self._pending.remove(job)
                    except ValueError:
                        pass
                    job.error = f"timed out: queued longer than the {job.deadline_s:.0f}s deadline without starting"
                    job._finalized = True
                    job.status = "cancelled"
                    job.finished_at = now
                    self._persist(job)
                elif job.status == "running":
                    job._cancel_requested.set()
                    job.error = f"timed out: exceeded the {job.deadline_s:.0f}s deadline; the worker was asked to stop"
                    self._finalize(job, status="error")

    def _finalize(self, job: Job, status: str, result: Any = None, error: Optional[str] = None):
        """Set the terminal state once. Later finishers (worker or watchdog) never overwrite it.
        Callers must hold self._cond."""
        if job._finalized:
            return
        job._finalized = True
        job.status = status
        if result is not None:
            job.result = result
        if error is not None:
            job.error = error
        job.finished_at = time.time()
        job.phase = None
        self._persist(job)

    def _watch(self):
        while True:
            time.sleep(SWEEP_INTERVAL_S)
            try:
                self._sweep()
            except Exception:  # the watchdog must never die
                pass

    def _run(self):
        while True:
            with self._cond:
                while not self._pending:
                    self._cond.wait()
                job = self._pending.popleft()
                if job.status != "queued":  # cancelled or timed out while waiting
                    continue
                job.status, job.started_at = "running", time.time()
                self._persist(job)
            try:
                result = job.fn(job)
            except Exception as e:  # reported to the client, never raised
                with self._cond:
                    if job._finalized:  # watchdog already timed it out / cancelled it
                        continue
                    self._finalize(job, status="error", error=str(e) or e.__class__.__name__)
                continue
            with self._cond:
                if job._finalized:  # timed out while running: keep that verdict
                    continue
                if job.cancel_requested:  # cancelled while running
                    self._finalize(job, status="cancelled")
                else:
                    self._finalize(job, status="done", result=result)
