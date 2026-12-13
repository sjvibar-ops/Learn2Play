"""Gunicorn production configuration for Learn2Play.

Redacts OAuth callback query strings (such as single-use authorization codes
and state values) and omits the Referer header from WSGI access logs by
logging %(U)s (query-free PATH_INFO) instead of %(r)s (raw request line).
"""

accesslog = "-"
errorlog = "-"
# Query-free request path (%(U)s) and no Referer (%(f)s) to prevent OAuth
# callback codes/state from leaking into application-controlled access logs.
access_log_format = '%(h)s %(t)s "%(m)s %(U)s %(H)s" %(s)s %(b)s "%(a)s"'
