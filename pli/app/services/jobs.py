"""간단한 백그라운드 작업 큐 (DB 테이블 jobs).

- enqueue(): 같은 dedup_key 로 대기·실행 중인 작업이 있으면 새로 만들지 않고 그 작업을 돌려준다(중복 실행 방지)
- 실행: 요청 직후 데몬 스레드가 처리. 스케줄러가 켜져 있으면 30초마다 남은 작업도 처리
- 실패 시 max_attempts 까지 재시도, 서버 재시작 시 RUNNING 으로 남은 작업은 QUEUED 로 복구
- 테스트(TESTING)에서는 즉시 동기 실행
외부 메일 발송·ERP 변경 같은 부수효과 작업은 등록하지 않는다.
"""
import json
import threading

from flask import current_app

from ..extensions import db
from ..models import Job, now

HANDLERS = {}
_lock = threading.Lock()


def handler(kind):
    def deco(fn):
        HANDLERS[kind] = fn
        return fn
    return deco


def enqueue(kind, params, dedup_key, user_id=None):
    existing = Job.query.filter(Job.dedup_key == dedup_key, Job.status.in_(("QUEUED", "RUNNING"))).first()
    if existing:
        return existing, False
    job = Job(kind=kind, dedup_key=dedup_key[:120], params_json=json.dumps(params, ensure_ascii=False),
              created_by=user_id)
    db.session.add(job)
    db.session.commit()
    if current_app.config.get("TESTING"):
        run(job)
    else:
        app = current_app._get_current_object()
        threading.Thread(target=_bg, args=(app,), daemon=True).start()
    return job, True


def _bg(app):
    with app.app_context():
        work_once()


def run(job):
    fn = HANDLERS.get(job.kind)
    job.status, job.started_at, job.attempts = "RUNNING", now(), (job.attempts or 0) + 1
    db.session.commit()
    try:
        if not fn:
            raise RuntimeError(f"알 수 없는 작업: {job.kind}")
        result = fn(job, json.loads(job.params_json or "{}"))
        job.status, job.progress = "DONE", 100
        job.result_json = json.dumps(result or {}, ensure_ascii=False)
        job.message = (result or {}).get("message", "완료")[:300]
    except Exception as e:  # 실패 기록 후 재시도 대기
        db.session.rollback()
        job = db.session.get(Job, job.id)
        job.status = "QUEUED" if job.attempts < job.max_attempts else "FAILED"
        job.message = f"{type(e).__name__}: {e}"[:300]
    job.finished_at = now()
    db.session.commit()
    return job


def work_once(limit=5):
    with _lock:
        done = 0
        for job in Job.query.filter_by(status="QUEUED").order_by(Job.id).limit(limit).all():
            run(job)
            done += 1
        return done


def recover():
    """서버 재시작 시 RUNNING 으로 멈춘 작업 복구."""
    n = 0
    for job in Job.query.filter_by(status="RUNNING").all():
        job.status = "QUEUED" if (job.attempts or 0) < job.max_attempts else "FAILED"
        job.message = "서버 재시작으로 중단 → " + ("재대기" if job.status == "QUEUED" else "실패 처리")
        n += 1
    if n:
        db.session.commit()
    return n


# ---------------------------------------------------------------- 작업 종류
@handler("rerun_stale")
def _rerun_stale(job, params):
    from ..models import ImpactResult
    from .reanalysis import rerun_stale
    rows = ImpactResult.query.filter(ImpactResult.id.in_(params.get("ids") or [-1]), ImpactResult.stale == 1).all()
    n = rerun_stale(rows, job.created_by)
    db.session.commit()
    return {"message": f"재분석 {len(rows)}건 대상, 결과 {n}건 갱신", "count": n}


@handler("collect")
def _collect(job, params):
    from .collector import collect
    new, runs = collect(job.created_by, "SCHEDULE" if params.get("scheduled") else "MANUAL")
    return {"message": f"신규 {new}건 · 실행 {len(runs)}채널", "new": new}
