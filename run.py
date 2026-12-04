"""Start the website:  python run.py   then open http://127.0.0.1:5000"""
import os

from app import create_app
from config import Config

app = create_app()

if __name__ == "__main__":
    if not os.path.exists(Config.DATABASE):
        # First run: build the database and load the demo data.
        from seed import seed
        seed(app)
    app.run(debug=True)
