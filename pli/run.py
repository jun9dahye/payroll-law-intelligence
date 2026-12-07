"""PLI 실행 진입점.

개발:  flask --app run seed   (최초 1회)
       flask --app run run --debug
운영(Windows): python run.py  (waitress)
"""
from app import create_app

app = create_app()

if __name__ == "__main__":
    try:
        from waitress import serve
        print("PLI: http://127.0.0.1:8000")
        serve(app, host="127.0.0.1", port=8000)
    except ImportError:
        app.run(host="127.0.0.1", port=8000)
