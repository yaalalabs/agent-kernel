"""What the identity components that call a service over HTTP share (#603).

The ``authzen`` authorizer and the ``rfc8693`` exchanger each keep one HTTP client for every caller, and the
``openfga`` authorizer sends a token to an address it is given. Two things follow for all three, and live here
once: a kept client must carry nothing from one caller's exchange into the next, and an address that is plain
``http`` to another host is worth a warning when the component is built.
"""

import ipaddress
from http.cookiejar import CookieJar, DefaultCookiePolicy
from urllib.parse import urlsplit


class ServiceHttp:
    """Checks and parts shared by the components that send a credential to a service over HTTP."""

    @staticmethod
    def no_cookies() -> CookieJar:
        """Return a cookie jar that accepts no cookie and so returns none.

        A client kept for the life of a component is shared by every caller it serves. With an ordinary jar a
        cookie one answer set (a session an endpoint opens for the token it was shown, a load balancer's
        affinity) would be sent with the next caller's request. The jar is handed to the client when it is
        built: clearing a shared jar after each request would race with a request another thread is building.

        :return: The jar, for ``httpx.Client(cookies=...)``.
        """
        return CookieJar(policy=DefaultCookiePolicy(allowed_domains=[]))

    @staticmethod
    def is_plain_to_another_host(address: str) -> bool:
        """Say whether an address is plain ``http`` to a host other than this machine.

        What is sent there travels unencrypted unless the network between encrypts it (a service mesh, a
        tunnel), which nothing here can see: the caller warns, and does not refuse. This machine is
        ``localhost``, a name under ``.localhost``, and a loopback address.

        :param address: An address already checked to be an http or https one with a host.
        :return: True for ``http`` to anything but this machine.
        """
        parts = urlsplit(address)
        if parts.scheme != "http":
            return False
        host = (parts.hostname or "").lower()
        if host == "localhost" or host.endswith(".localhost"):
            return False
        try:
            return not ipaddress.ip_address(host).is_loopback
        except ValueError:
            return True
