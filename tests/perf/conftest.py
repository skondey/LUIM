"""Keep pytest away from the Locust harness: it needs ``locust`` and a live server."""

collect_ignore = ["locustfile.py"]
