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

  // USR-01, USR-02: user form. Shows the entity only for Solicitante and the consult entities
  // only for Consulta, and clears a field when it is hidden so that a value the user can no
  // longer see is not sent. Without JavaScript every field is shown and the server validates.
  // Role values: apps.core.permissions.Role.
  window.Alpine.data("roleFields", () => ({
    role: "",
    init() {
      this.role = this.$refs.role ? this.$refs.role.value : "";
    },
    sync() {
      this.role = this.$refs.role.value;
      if (!this.showEntity && this.$refs.entity) {
        this.$refs.entity.value = "";
      }
      if (!this.showConsult && this.$refs.consult) {
        for (const option of this.$refs.consult.options) {
          option.selected = false;
        }
      }
    },
    get showEntity() {
      return this.role === "Solicitante";
    },
    get showConsult() {
      return this.role === "Consulta";
    },
  }));

  // TKT-01: requester of a new ticket. The htmx search lists contacts as buttons with
  // data-id and data-label; picking one fills the hidden "requester" field. The label of a
  // requester picked before a validation error comes back in data-label of the fieldset.
  window.Alpine.data("requesterPicker", () => ({
    label: "",
    init() {
      this.label = this.$el.dataset.label || "";
    },
    pick(event) {
      const option = event.currentTarget;
      this.$refs.requester.value = option.dataset.id;
      this.label = option.dataset.label;
    },
    clear() {
      this.$refs.requester.value = "";
      this.label = "";
    },
    get hasSelection() {
      return this.label !== "";
    },
    get noSelection() {
      return this.label === "";
    },
  }));
});
