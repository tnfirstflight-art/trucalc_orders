/** @odoo-module **/

const formSelector =
    ".o_trucalc_order_form:not([data-trucalc-sticky-tabs-ready])";

function initializeStickyTabs(form) {
    const statusbar = form.querySelector(".o_form_statusbar");
    const nativeHeaders = form.querySelector(".o_notebook_headers");
    const content = form.querySelector(".o_notebook_content");
    if (!statusbar || !nativeHeaders || !content) {
        return;
    }

    const navigation = document.createElement("div");
    navigation.className = "o_trucalc_order_tab_navigation";
    navigation.setAttribute("role", "tablist");
    navigation.setAttribute("aria-label", "Order Detail sections");
    statusbar.appendChild(navigation);
    nativeHeaders.dataset.trucalcNativeTabs = "true";

    let nativeTabs = [];
    let signature = "";

    const updateHeaderHeight = () => {
        const zoom = parseFloat(
            getComputedStyle(document.documentElement).zoom
        ) || 1;
        form.style.setProperty(
            "--trucalc-order-sticky-header-height",
            `${Math.ceil(statusbar.getBoundingClientRect().height / zoom)}px`
        );
    };

    const revealSelectedContent = () => {
        updateHeaderHeight();
        content.scrollIntoView({ block: "start", behavior: "auto" });
    };

    const activate = (index, focus = false) => {
        const nativeTab = nativeTabs[index];
        if (!nativeTab) {
            return;
        }
        nativeTab.click();
        requestAnimationFrame(() => requestAnimationFrame(() => {
            syncNavigation();
            if (focus) {
                navigation.querySelectorAll("[role='tab']")[index]?.focus();
            }
            revealSelectedContent();
        }));
    };

    const onKeydown = (event) => {
        const tabs = [...navigation.querySelectorAll("[role='tab']")];
        const current = tabs.indexOf(event.target);
        if (current < 0) {
            return;
        }
        let target = current;
        if (event.key === "ArrowRight") {
            target = (current + 1) % tabs.length;
        } else if (event.key === "ArrowLeft") {
            target = (current - 1 + tabs.length) % tabs.length;
        } else if (event.key === "Home") {
            target = 0;
        } else if (event.key === "End") {
            target = tabs.length - 1;
        } else if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            activate(current, true);
            return;
        } else {
            return;
        }
        event.preventDefault();
        activate(target, true);
    };

    const rebuildNavigation = () => {
        navigation.replaceChildren();
        nativeTabs.forEach((nativeTab, index) => {
            const tab = document.createElement("button");
            tab.type = "button";
            tab.className = "o_trucalc_order_tab";
            tab.setAttribute("role", "tab");
            tab.textContent = nativeTab.textContent.trim();
            const controls = nativeTab.getAttribute("aria-controls");
            if (controls) {
                tab.setAttribute("aria-controls", controls);
            }
            tab.addEventListener("click", () => activate(index));
            tab.addEventListener("keydown", onKeydown);
            navigation.appendChild(tab);
        });
    };

    function syncNavigation() {
        nativeTabs = [...nativeHeaders.querySelectorAll(".nav-link")];
        const nextSignature = nativeTabs.map((tab) => tab.textContent.trim()).join("|");
        if (nextSignature !== signature) {
            signature = nextSignature;
            rebuildNavigation();
        }
        const tabs = navigation.querySelectorAll("[role='tab']");
        nativeTabs.forEach((nativeTab, index) => {
            const active = nativeTab.classList.contains("active")
                || nativeTab.getAttribute("aria-selected") === "true";
            if (tabs[index]) {
                tabs[index].className = active
                    ? "o_trucalc_order_tab active"
                    : "o_trucalc_order_tab";
            }
            tabs[index]?.setAttribute("aria-selected", String(active));
            tabs[index]?.setAttribute("tabindex", active ? "0" : "-1");
        });
        updateHeaderHeight();
    }

    new MutationObserver(syncNavigation).observe(nativeHeaders, {
        attributes: true,
        attributeFilter: ["aria-selected", "class"],
        childList: true,
        subtree: true,
    });
    new ResizeObserver(updateHeaderHeight).observe(statusbar);
    form.dataset.trucalcStickyTabsReady = "true";
    syncNavigation();
}

function initializePendingForms() {
    document.querySelectorAll(formSelector).forEach(initializeStickyTabs);
}

const observer = new MutationObserver(initializePendingForms);

if (document.body) {
    observer.observe(document.body, { childList: true, subtree: true });
    initializePendingForms();
} else {
    document.addEventListener("DOMContentLoaded", () => {
        observer.observe(document.body, { childList: true, subtree: true });
        initializePendingForms();
    }, { once: true });
}
