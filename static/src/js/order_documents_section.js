/** @odoo-module **/

const sectionSelector =
    ".o_trucalc_order_form .o_trucalc_documents_section:not([data-trucalc-documents-ready])";

function initializeDocumentsSection(section) {
    const list = section.querySelector(".o_field_x2many .o_list_renderer");
    if (!list) {
        return;
    }
    section.open = Boolean(list.querySelector(".o_data_row"));
    section.dataset.trucalcDocumentsReady = "true";
}

function initializePendingSections() {
    document.querySelectorAll(sectionSelector).forEach(initializeDocumentsSection);
}

const observer = new MutationObserver(initializePendingSections);

if (document.body) {
    observer.observe(document.body, { childList: true, subtree: true });
    initializePendingSections();
} else {
    document.addEventListener("DOMContentLoaded", () => {
        observer.observe(document.body, { childList: true, subtree: true });
        initializePendingSections();
    }, { once: true });
}
