"""Background workers (task 9.3).

* :mod:`ddi_ai.workers.scripts`: lesson-script jobs, the local asyncio
  executor, the Celery executor and the dispatcher that fans out, retries and
  respects the run's cost cap.
* :mod:`ddi_ai.workers.celery_app`: the Celery app (broker / backend =
  ``redis.url``) and the ``generate_lesson_script`` task. Start a worker with::

      celery -A ddi_ai.workers.celery_app worker --loglevel=info

  (add ``--pool=solo`` on Windows).
"""
