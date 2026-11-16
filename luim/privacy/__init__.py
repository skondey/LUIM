"""Privacy_Service (paid-access tasks 13.x; Req 21, 22).

Submodules are imported directly (no eager imports here, so the package stays light):

* :mod:`luim.privacy.reauth` - 5-minute re-authentication claim bound to the Session (task 13.1).
* :mod:`luim.privacy.deletion` - account deletion request and step runner (task 13.4).
* :mod:`luim.privacy.export` - encrypted data-subject export ZIP, notice, 7-day download (task 13.2).
* :mod:`luim.privacy.retention` - per-category retention purge, ``run_retention`` (task 13.5).
* :mod:`luim.privacy.legal` - legal documents in effect, re-acceptance (``Subject.needs_terms``),
  ``legal_acceptances`` + audit, cookie-consent records, PII categories view (task 13.7).
"""
