/**
 * Strict scoped DOM query helper that fails fast when expected layout nodes are missing.
 * @template {Element} T
 * @param {ParentNode} root
 * @param {string} selector
 * @returns {T}
 */
export function requireEl(root, selector) {
  const el = root.querySelector(selector);
  if (!el) {
    throw new Error(`Missing required UI element: ${selector}`);
  }
  return /** @type {T} */ (el);
}

