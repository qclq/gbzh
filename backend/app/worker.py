import logging
from threading import Event, Thread

from .main import app, Settings
from .uploads import work_forever
from .video_playback import work_videos

if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    settings = Settings()
    runtime = app.state.runtime
    runtime.start()
    stop = Event()
    Thread(target=work_videos, args=(app.state.engine, app.state.storage, runtime, stop),
           name='video-playback', daemon=True).start()
    try:
        work_forever(app.state.engine, settings.upload_dir, app.state.storage, runtime)
    finally:
        stop.set()
        runtime.close()
