"""Optional, count-only activity requests."""
from http.client import HTTPSConnection, HTTPException

INTERVAL = 24 * 60 * 60


def report_activity(stop, data):
    while not stop.is_set():
        if (data / 'activity-opt-in').is_file():
            connection = HTTPSConnection('nvr.unix-bg.org', timeout=5)
            try:
                connection.request('HEAD', '/installation-active')
                with connection.getresponse():
                    pass
            except (OSError, HTTPException):
                pass
            finally:
                connection.close()
        if stop.wait(INTERVAL):
            return
