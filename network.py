"""Connections with a hard time limit and without redirects, for connect.py and describe.py. Python standard library only."""
import http.client
import ipaddress
import socket
import ssl
import time
import urllib.request


def at_home(ip):
    """An address on this machine, in a home network or in a private VPN."""
    ip = ipaddress.ip_address(ip.partition("%")[0])
    ip = getattr(ip, "ipv4_mapped", None) or ip
    shared = ip.version == 4 and ip in ipaddress.ip_network("100.64.0.0/10")   # Tailscale and the like
    return not (ip.is_unspecified or ip.is_multicast or ip.is_link_local) and (ip.is_private or ip.is_loopback or shared)


class NotAtHome(OSError):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect could carry the key and the pictures to another server."""
    def redirect_request(self, *_):
        return None


class Deadline:
    """For a socket: every send and read gets only the time that is left, so a trickle of data can't stretch a limit."""
    deadline = 0

    def limit(self):
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("Out of time")
        self.settimeout(left)

    def recv_into(self, *args):
        self.limit()
        return super().recv_into(*args)

    def send(self, *args):
        self.limit()
        return super().send(*args)

    def sendall(self, *args):
        self.limit()
        return super().sendall(*args)


class PlainSocket(Deadline, socket.socket):
    pass


class TlsSocket(Deadline, ssl.SSLSocket):
    pass


class PlainConnection(http.client.HTTPConnection):
    def connect(self):
        deadline = time.monotonic() + self.timeout
        super().connect()
        self.sock = PlainSocket(fileno=self.sock.detach())
        self.sock.deadline = deadline


class TlsConnection(http.client.HTTPSConnection):
    def connect(self):
        deadline = time.monotonic() + self.timeout
        super().connect()   # makes a TlsSocket, because the context below says so
        self.sock.deadline = deadline


def dial(address, timeout=None, source_address=None):
    """Looks the name up once, and only connects to what it then checked. A name can lead somewhere else the next time."""
    found, problem = socket.getaddrinfo(*address, type=socket.SOCK_STREAM), OSError("No address")
    if not all(at_home(row[4][0]) for row in found):
        raise NotAtHome("Not a private address")
    for family, kind, protocol, _, place in found:
        sock = socket.socket(family, kind, protocol)
        try:
            sock.settimeout(timeout)
            sock.connect(place)
            return sock
        except OSError as e:
            problem = e
            sock.close()
    raise problem


class AtHome:
    def __init__(self, *args, **more):
        super().__init__(*args, **more)
        self._create_connection = dial   # http.client connects with this, and checks a certificate against the name as usual


class PlainAtHome(AtHome, PlainConnection):
    pass


class TlsAtHome(AtHome, TlsConnection):
    pass


TLS = ssl.create_default_context()
TLS.sslsocket_class = TlsSocket


def opener(plain, tls):
    class Plain(urllib.request.HTTPHandler):
        def http_open(self, request):
            return self.do_open(plain, request)

    class Tls(urllib.request.HTTPSHandler):
        def https_open(self, request):
            return self.do_open(tls, request, context=TLS)
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect, Plain, Tls)


OPENER = opener(PlainConnection, TlsConnection)
HOME_OPENER = opener(PlainAtHome, TlsAtHome)   # only for addresses at home
