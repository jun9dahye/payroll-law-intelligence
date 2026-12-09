"""APScheduler 배치 (PLI_SCHEDULER=1 일 때).

- 법령 수집: 1분마다 확인. 기본은 매일 정해진 시각(06:00)에 1회 실행.
  그 시각에 서버가 꺼져 있었으면 켜진 직후 한 번 따라잡아 실행한다. 관리자가 'N시간마다' 방식으로 바꿀 수도 있다.
  설정은 화면에서 바꾸면 재시작 없이 반영된다.
- 알림 생성: 매일 08:00 (같은 날 중복 생성 방지)
- 백그라운드 작업 큐: 30초마다 대기 작업 처리
"""
from datetime import datetime, timedelta

from apscheduler.schedulers.background import BackgroundScheduler


def collect_due(now=None):
    from ..models import AppMeta
    from ..extensions import db
    from .collector import daily_at, interval_hours, schedule_mode
    now = now or datetime.now()
    meta = db.session.get(AppMeta, "collect_last_run")
    try:
        last = datetime.fromisoformat(meta.value[:19]) if meta and meta.value else None
    except ValueError:
        last = None
    if schedule_mode() == "DAILY":
        hh, mm = map(int, daily_at().split(":"))
        slot = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if now < slot:
            slot -= timedelta(days=1)  # 오늘 시각 전이면 어제 시각 기준으로 놓친 실행만 확인
        return last is None or last < slot
    return last is None or now - last >= timedelta(hours=interval_hours())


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

    sched.add_job(collect_job, "interval", minutes=1, id="collect", next_run_time=datetime.now() + timedelta(seconds=30))
    sched.add_job(notify_job, "cron", hour=8, minute=0, id="notify")
    sched.add_job(jobs_job, "interval", seconds=30, id="jobs")
    sched.start()
    return sched
