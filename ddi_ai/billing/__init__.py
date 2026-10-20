"""Billing_Service (Req 8-11): Plans, checkout, webhooks, Entitlements and the Credit_Ledger.

Kept light on purpose: submodules are imported where they are used, so
``import ddi_ai.billing.plans`` does not pull in Stripe, SQLAlchemy or Celery.
"""
