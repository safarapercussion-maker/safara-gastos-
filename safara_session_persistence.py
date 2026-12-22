"""Opaque browser sessions for the existing Safara username/password login."""

import hashlib
import re
import secrets


_TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9_-]{43}$")


def new_session_token() -> str:
    return secrets.token_urlsafe(32)


def session_token_hash(token: str) -> str | None:
    if not isinstance(token, str) or not _TOKEN_PATTERN.fullmatch(token):
        return None
    return hashlib.sha256(token.encode("ascii")).hexdigest()


# sessionStorage survives a refresh in the same tab and disappears when the tab
# is closed. Only this opaque token reaches the browser; passwords stay server-side.
# The component code is static and never interpolates user-provided HTML or JS.
SESSION_BRIDGE_JS = """
export default function(component) {
  const { data, setStateValue } = component;
  const key = "safara_session_v1";
  const valid = value => /^[A-Za-z0-9_-]{43}$/.test(value || "");
  // Keep the approved corporate icon in home-screen shortcuts.
  // Failures here must never block session restoration.
  try {
    const assets = "/app/static/";
    const upsert = (rel, href, sizes) => {
      let link = document.head.querySelector(`link[rel="${rel}"][data-safara-icon="1"]`);
      if (!link) {
        link = document.createElement("link");
        link.rel = rel;
        link.dataset.safaraIcon = "1";
        document.head.appendChild(link);
      }
      link.href = href;
      if (sizes) link.setAttribute("sizes", sizes);
    };
    upsert("apple-touch-icon", assets + "safara-icon-180.png", "180x180");
    document.head.querySelectorAll('link[rel="manifest"]:not([data-safara-icon="1"])')
      .forEach(link => link.remove());
    upsert("manifest", assets + "safara-manifest.json");
  } catch (_) {
    // Keep login available even if a browser rejects an icon link.
  }
  try {
    if (data?.action === "clear") {
      sessionStorage.removeItem(key);
    } else if (data?.action === "set" && valid(data.token)) {
      sessionStorage.setItem(key, data.token);
    }
    let token = sessionStorage.getItem(key) || "";
    if (!valid(token)) {
      sessionStorage.removeItem(key);
      token = "";
    }
    setStateValue("session_token", token);
  } catch (_) {
    setStateValue("session_token", "");
  }
}
"""
