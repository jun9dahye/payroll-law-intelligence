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
            from .models import install_db_extras
            install_db_extras(force=True)
        run()
        from seeds.demo_v2 import run_v2
        run_v2()
        click.echo("시드 완료. 로그인 계정은 seeds/seed_data.py 의 USERS 를 확인하세요.")

    @app.cli.command("seed-demo-v2")
    def seed_v2_cmd():
        """기존 데이터를 지우지 않고 v2 데모 보강 데이터(검증된 가산율·데모 명부·KPI 목표)를 추가한다."""
        from seeds.demo_v2 import run_v2
        run_v2()

    @app.cli.command("collect")
    def collect_cmd():
        """국가법령정보 Open API 수집."""
        from .services.collector import CollectError, collect
        try:
            n, runs = collect(None, "MANUAL")
            click.echo(f"신규 {n}건")
            for r in runs:
                click.echo(f" - {r.source_code}: {r.status} 신규 {r.new_count or 0} 변경 {r.updated_count or 0}"
                           + (f" ({r.error})" if r.error else ""))
        except CollectError as e:
            click.echo(str(e))

    @app.cli.command("reset-passwords")
    @click.option("--out", default=None, help="새 비밀번호를 적을 파일 (기본: instance/accounts.txt)")
    def reset_passwords_cmd(out):
        """모든 사용자 비밀번호를 무작위 값으로 바꾸고 파일에만 기록한다(화면에 출력하지 않음)."""
        import secrets
        from pathlib import Path
        from .models import User
        from .services.audit import log
        path = Path(out) if out else Path(app.instance_path) / "accounts.txt"
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"
        lines = ["# PLI 계정 (외부 공유용). 이 파일은 git 에 올리지 마세요.", "# 사번\t이름\t역할\t비밀번호"]
        for u in User.query.order_by(User.id).all():
            pw = "".join(secrets.choice(alphabet) for _ in range(14))
            u.set_password(pw)
            u.failed_login, u.locked_until = 0, None
            log("PASSWORD_RESET", "user", u.id, None, {"by": "cli"})
            lines.append(f"{u.employee_no}\t{u.name}\t{u.role}\t{pw}")
        db.session.commit()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        click.echo(f"{len(lines) - 2}개 계정 비밀번호 변경 → {path}")

    @app.cli.command("notify")
    def notify_cmd():
        """오늘 기준 알림 생성."""
        from .services.notify import generate
        click.echo(f"알림 {generate()}건 생성")
