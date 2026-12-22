"""Home-screen icon links for Streamlit and its Cloud wrapper."""

HOME_ICON_JS = """
export default function() {
  const assetUrl = new URL("app/static/", window.location.href);
  const documents = [document];
  try {
    if (window.top.document !== document) documents.push(window.top.document);
  } catch (_) {
    // A cross-origin wrapper still leaves the app's own document available.
  }
  for (const page of documents) {
    try {
      const head = page.head;
      for (const rel of ["apple-touch-icon", "manifest"]) {
        head.querySelectorAll(`link[rel="${rel}"]:not([data-safara-icon="1"])`)
          .forEach(link => link.remove());
      }
      const upsert = (rel, file, sizes) => {
        let link = head.querySelector(`link[rel="${rel}"][data-safara-icon="1"]`);
        if (!link) {
          link = page.createElement("link");
          link.rel = rel;
          link.dataset.safaraIcon = "1";
          head.appendChild(link);
        }
        link.href = new URL(file, assetUrl).href;
        if (sizes) link.setAttribute("sizes", sizes);
      };
      upsert("apple-touch-icon", "safara-icon-v2-180.png", "180x180");
      upsert("manifest", "safara-manifest-v2.json");
    } catch (_) {
      // Icons cannot block access to the application.
    }
  }
}
"""
