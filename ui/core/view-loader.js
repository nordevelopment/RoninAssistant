/**
 * Fetch and mount HTML view partials in parallel before controllers bind to the DOM.
 * @param {Array<{ container: Element, templateUrl: string }>} entries
 */
export async function mountViewPartials(entries) {
  const loaded = await Promise.all(
    entries.map(async ({ container, templateUrl }) => {
      const response = await fetch(templateUrl, { cache: "no-cache" });
      if (!response.ok) {
        throw new Error(`Failed to load view template ${templateUrl} (${response.status})`);
      }
      const html = await response.text();
      return { container, html };
    })
  );

  for (const { container, html } of loaded) {
    container.innerHTML = html;
  }
}

