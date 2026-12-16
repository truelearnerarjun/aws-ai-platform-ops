"""AI operations toolkit for the aws-ai-platform-ops platform.

One package, one Lambda zip, several entry points:

* ``aiops.api.handler``          - Ops API (Lambda Function URL behind CloudFront)
* ``aiops.incident.collect`` ... - Step Functions incident responder tasks
* ``python -m aiops.cli``        - plan review, drift doctor and event recording in CI
"""

__version__ = "1.0.0"
