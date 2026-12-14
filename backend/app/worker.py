import logging

from .main import app, Settings
from .uploads import work_forever

if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    settings = Settings()
    runtime = app.state.runtime
    runtime.start()
    try:
        work_forever(app.state.engine, settings.upload_dir, app.state.storage, runtime)
    finally:
        runtime.close()
