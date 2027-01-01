"""The few Kubernetes API calls the controller needs. Stdlib only."""
import json
import ssl
import urllib.error
import urllib.request
from pathlib import Path

INSIDE = Path("/var/run/secrets/kubernetes.io/serviceaccount")
FLEET = "/apis/fleet.dylantombs.github.io/v1"


class KubeError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code


class Kube:
    """Talks to the cluster it runs in, or to `kubectl proxy` at a given address."""

    def __init__(self, url: str | None = None, namespace: str | None = None):
        self.url, self.context = (url or "https://kubernetes.default.svc").rstrip("/"), None
        self.namespace = namespace or ((INSIDE / "namespace").read_text().strip() if not url else "default")
        self.inside = not url
        if self.inside:
            self.context = ssl.create_default_context(cafile=str(INSIDE / "ca.crt"))

    def call(self, method: str, path: str, body=None, kind="application/json", raw=False):
        headers = {"Content-Type": kind, "Accept": "application/json, */*"}
        if self.inside:  # the token is changed now and then, so read it each time
            headers["Authorization"] = f"Bearer {(INSIDE / 'token').read_text().strip()}"
        request = urllib.request.Request(self.url + path, json.dumps(body).encode() if body is not None else None, headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=20, context=self.context) as reply:
                data = reply.read()
        except urllib.error.HTTPError as exc:
            try:
                why = json.loads(exc.read()).get("message", exc.reason)
            except ValueError:
                why = exc.reason
            raise KubeError(exc.code, why) from exc
        except OSError as exc:
            raise KubeError(0, str(exc)) from exc
        return data.decode(errors="replace") if raw else json.loads(data)

    def _path(self, kind: str) -> str:
        group = {"agents": FLEET, "tasks": FLEET, "jobs": "/apis/batch/v1"}.get(kind, "/api/v1")
        return f"{group}/namespaces/{self.namespace}/{kind}"

    def list(self, kind: str, labels: str = "") -> list:
        return self.call("GET", self._path(kind) + (f"?labelSelector={labels}" if labels else ""))["items"]

    def get(self, kind: str, name: str) -> dict:
        return self.call("GET", f"{self._path(kind)}/{name}")

    def create(self, kind: str, body: dict) -> bool:
        """False if one with this name is already there, which makes every create safe to repeat."""
        try:
            self.call("POST", self._path(kind), body)
            return True
        except KubeError as exc:
            if exc.code == 409:
                return False
            raise

    def set_status(self, name: str, status: dict) -> None:
        self.call("PATCH", f"{self._path('tasks')}/{name}/status", {"status": status}, "application/merge-patch+json")

    def delete(self, kind: str, name: str) -> None:
        try:
            self.call("DELETE", f"{self._path(kind)}/{name}?propagationPolicy=Background")
        except KubeError as exc:
            if exc.code != 404:
                raise

    def logs(self, pod: str, most: int = 400_000) -> str:
        return self.call("GET", f"{self._path('pods')}/{pod}/log?limitBytes={most}", raw=True)
