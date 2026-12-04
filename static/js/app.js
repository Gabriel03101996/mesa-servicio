/*
 * Alpine.js components (FND-06). Alpine uses its CSP build, which cannot evaluate inline
 * expressions: every component is registered here and templates reference only property and
 * method names. Load this file before Alpine (both deferred, in that order).
 */
document.addEventListener("alpine:init", () => {
  window.Alpine.data("sidebar", () => ({
    open: false,
    toggle() {
      this.open = !this.open;
    },
    close() {
      this.open = false;
    },
    // Alpine removes an attribute bound to `false`, so aria-expanded needs a string.
    get expanded() {
      return this.open ? "true" : "false";
    },
    get panelClass() {
      return this.open ? "is-open" : "";
    },
  }));
});
