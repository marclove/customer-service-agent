"""Ingress package (F1 Ingest): simulates inbound email delivery for the POC.

Parses raw RFC 5322 email fixtures and drops them into S3 + EventBridge with
the same shape an SES inbound receipt rule would produce, so the rest of the
pipeline (workflow ingest step) can't tell the difference between a real SES
delivery and a simulated one.
"""
