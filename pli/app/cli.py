"""flask CLI 명령: seed, collect, notify, reset-db."""
import click

from .extensions import db


def register_cli(app):
    @app.cli.command("seed")
    @click.option("--reset", is_flag=True, help="기존 DB를 지우고 다시 만든다")
    def seed_cmd(reset):
        """가상 고객사·샘플 법령·기준표 시드 데이터를 넣는다."""
        from seeds.seed_data import run
        if reset:
            db.drop_all()
            db.session.execute(db.text("DROP TABLE IF EXISTS rag_fts"))
            db.session.commit()
            db.create_all()
            from .models import install_sqlite_extras
            install_sqlite_extras()
        run()
        click.echo("시드 완료. 로그인 계정은 seeds/seed_data.py 의 USERS 를 확인하세요.")

    @app.cli.command("collect")
    def collect_cmd():
        """국가법령정보 Open API 수집."""
        from .services.collector import CollectError, collect
        try:
            n, errs = collect()
            click.echo(f"신규 {n}건, 오류 {len(errs)}건")
            for e in errs:
                click.echo(f" - {e}")
        except CollectError as e:
            click.echo(str(e))

    @app.cli.command("notify")
    def notify_cmd():
        """오늘 기준 알림 생성."""
        from .services.notify import generate
        click.echo(f"알림 {generate()}건 생성")
