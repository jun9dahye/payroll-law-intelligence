"""APScheduler 배치 (PLI_SCHEDULER=1 일 때). 07:00 법령 수집, 08:00 알림 생성."""
from apscheduler.schedulers.background import BackgroundScheduler


def start_scheduler(app):
    sched = BackgroundScheduler(timezone="Asia/Seoul")

    def collect_job():
        with app.app_context():
            from .collector import CollectError, collect
            try:
                collect()
            except CollectError as e:
                app.logger.warning("법령 수집 건너뜀: %s", e)

    def notify_job():
        with app.app_context():
            from .notify import generate
            generate()

    sched.add_job(collect_job, "cron", hour=7, minute=0, id="collect")
    sched.add_job(notify_job, "cron", hour=8, minute=0, id="notify")
    sched.start()
    return sched
