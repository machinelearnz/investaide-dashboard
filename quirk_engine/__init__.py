"""quirk_engine package."""

# Inject OS / Windows trust store into Python's SSL context so corporate proxies
# and SSL certificates are recognized automatically.
try:
    import truststore
    truststore.inject_into_ssl()
except Exception:
    pass

