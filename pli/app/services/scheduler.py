"""APScheduler 배치 (PLI_SCHEDULER=1 일 때).

- 법령 수집: 10분마다 확인하여 '마지막 실행 + 관리자 설정 주기(시간)'가 지났을 때만 실행 → 주기를 화면에서 바꾸면 재시작 없이 반영
- 알림 생성: 매일 08:00 (같은 날 중복 생성 방지)
- 백그라운드 작업 큐: 30초마다 대기 작업 처리
"""
from datetime import datetime, timedelta

from apscheduler.schedulers.background import BackgroundScheduler


def collect_due(now=None):
    from ..models import AppMeta
    from ..extensions import db
    from .collector import interval_hours
    now = now or datetime.now()
    meta = db.session.get(AppMeta, "collect_last_run")
    if not meta or not meta.value:
        return True
    try:
        last = datetime.fromisoformat(meta.value[:19])
    except ValueError:
        return True
    return now - last >= timedelta(hours=interval_hours())


def start_scheduler(app):
    sched = BackgroundScheduler(timezone="Asia/Seoul")

    def collect_job():
        with app.app_context():
            from .collector import CollectError, collect
            if not collect_due():
                return
            try:
                collect(None, "SCHEDULE")
            except CollectError as e:
                app.logger.warning("법령 수집 건너뜀: %s", e)

    def notify_job():
        with app.app_context():
            from .notify import generate_if_due
            generate_if_due()

    def jobs_job():
        with app.app_context():
            from .jobs import work_once
            work_once()

    sched.add_job(collect_job, "interval", minutes=10, id="collect", next_run_time=datetime.now() + timedelta(seconds=30))
    sched.add_job(notify_job, "cron", hour=8, minute=0, id="notify")
    sched.add_job(jobs_job, "interval", seconds=30, id="jobs")
    sched.start()
    return sched
