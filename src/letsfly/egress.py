"""The core's line to its egress proxy, for the plain-HTTP routes it answers besides the tunnels."""
import http.client


def send(method, path):
    """(status, body) of one request to the proxy, or None when there is no proxy to answer. http.client reads no
    proxy env, so HTTP_PROXY does not route it elsewhere."""
    try:
        connection = http.client.HTTPConnection("proxy", 3128, timeout=10)
        try:
            connection.request(method, path)
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()
    except Exception:  # noqa: BLE001 - no proxy (the tests, a bare docker run) is no answer
        return None
