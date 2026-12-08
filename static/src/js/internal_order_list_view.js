/** @odoo-module **/

import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { useSortable } from "@web/core/utils/sortable_owl";
import {
    DateTimeField,
    dateField,
} from "@web/views/fields/datetime/datetime_field";
import { ListRenderer } from "@web/views/list/list_renderer";
import { listView } from "@web/views/list/list_view";
import {
    onMounted,
    onPatched,
    onWillDestroy,
    onWillStart,
    useExternalListener,
    useRef,
} from "@odoo/owl";

const FALLBACK_DEFAULTS = [
    "order_number",
    "company_id",
    "borrower",
    "property_address",
    "service_type",
    "due_date",
    "status",
];
const FALLBACK_ORDER = [
    "order_number",
    "company_id",
    "borrower",
    "property_address",
    "city",
    "state",
    "zip_code",
    "county",
    "property_type",
    "service_type",
    "order_date",
    "due_date",
    "status",
    "assigned_vendor_id",
    "vendor_engaged_at",
    "vendor_delivery_date",
    "reviewer_user_id",
    "review_due_date",
    "completed_at",
    "requestor_id",
    "loan_number",
    "current_agreed_fee",
];

export function formatInternalOrderUsDate(value) {
    return value ? value.toFormat("MM/dd/yyyy") : "";
}

class InternalOrderUsDateField extends DateTimeField {
    getFormattedValue(valueIndex) {
        return formatInternalOrderUsDate(this.values[valueIndex]);
    }
}

registry.category("fields").add("trucalc_internal_order_us_date", {
    ...dateField,
    component: InternalOrderUsDateField,
    supportedTypes: ["date", "datetime"],
});

export class InternalOrderListRenderer extends ListRenderer {
    static template = "trucalc_orders.InternalOrderListRenderer";

    setup() {
        super.setup();
        this.orm = useService("orm");
        this.trucalcNotification = useService("notification");
        this.trucalcPreferences = null;
        this.trucalcConfirmedPreferences = null;
        this.trucalcPreferenceLoadFailed = false;
        this.trucalcMutationQueue = Promise.resolve();
        this.trucalcUiGeneration = 0;
        this.trucalcQueueEpoch = 0;
        this.trucalcApplyFrame = null;
        this.trucalcApplyTimer = null;
        this.trucalcColumnOrderRef = useRef("trucalcColumnOrder");
        useSortable({
            ref: this.trucalcColumnOrderRef,
            elements: ".o_trucalc_column_order_item:not(.o_trucalc_column_order_locked)",
            handle: ".o_trucalc_column_drag_handle",
            cursor: "grabbing",
            onDrop: (params) => this.onTrucalcColumnDrop(params),
        });

        onWillStart(async () => {
            try {
                const preferences = await this.orm.call(
                    "res.users",
                    "trucalc_get_internal_order_list_preferences",
                    []
                );
                this.trucalcPreferences = this._clonePreferences(preferences);
                this.trucalcConfirmedPreferences = this._clonePreferences(preferences);
            } catch (error) {
                this.trucalcPreferenceLoadFailed = true;
                this.trucalcNotification.add(
                    "Your saved Orders column preferences could not be loaded. Defaults are being used.",
                    { type: "warning" }
                );
            }
        });
        onMounted(() => this._scheduleExplicitWidths());
        onPatched(() => this._scheduleExplicitWidths());
        useExternalListener(window, "resize", () => this._scheduleExplicitWidths());
        onWillDestroy(() => {
            if (this.trucalcApplyFrame !== null) {
                cancelAnimationFrame(this.trucalcApplyFrame);
            }
            if (this.trucalcApplyTimer !== null) {
                clearTimeout(this.trucalcApplyTimer);
            }
        });
    }

    _clonePreferences(preferences) {
        return {
            ...preferences,
            columns: [...(preferences.columns || [])],
            order: [...(preferences.order || preferences.allowed_columns || FALLBACK_ORDER)],
            widths: { ...(preferences.widths || {}) },
            allowed_columns: [...(preferences.allowed_columns || [])],
            default_order: [...(preferences.default_order || FALLBACK_ORDER)],
            default_columns: [...(preferences.default_columns || FALLBACK_DEFAULTS)],
        };
    }

    computeOptionalActiveFields() {
        const selected = new Set(
            this.trucalcPreferences?.columns || FALLBACK_DEFAULTS
        );
        const active = {};
        for (const column of this.allColumns) {
            if (column.type === "field" && column.optional) {
                active[column.name] = selected.has(column.name);
            }
        }
        return active;
    }

    getActiveColumns() {
        const active = super.getActiveColumns();
        const order = this.trucalcPreferences?.order || FALLBACK_ORDER;
        const byName = new Map(
            active
                .filter((column) => column.type === "field")
                .map((column) => [column.name, column])
        );
        const ordered = order.flatMap((name) => byName.has(name) ? [byName.get(name)] : []);
        const orderedNames = new Set(ordered.map((column) => column.name));
        return [
            ...ordered,
            ...active.filter(
                (column) => column.type !== "field" || !orderedNames.has(column.name)
            ),
        ];
    }

    get trucalcColumnItems() {
        if (!this.trucalcPreferences) {
            return [];
        }
        const columns = new Map(
            this.allColumns
                .filter((column) => column.type === "field")
                .map((column) => [column.name, column])
        );
        const lastIndex = this.trucalcPreferences.order.length - 1;
        return this.trucalcPreferences.order.flatMap((name, index) => {
            const column = columns.get(name);
            if (!column) {
                return [];
            }
            return [{
                name,
                label: column.label,
                value: name === "order_number" || this.optionalActiveFields[name],
                mandatory: name === "order_number",
                canMoveUp: index > 1,
                canMoveDown: index > 0 && index < lastIndex,
            }];
        });
    }

    saveOptionalActiveFields() {
        // This scoped view intentionally never reads or writes Odoo's localStorage
        // optional-field key. Its preferences belong to the authenticated account.
    }

    async toggleOptionalField(fieldName) {
        if (!this.trucalcPreferences || this.trucalcPreferenceLoadFailed) {
            this._notifyPreferencesUnavailable();
            return;
        }
        const allowed = new Set(this.trucalcPreferences.allowed_columns);
        if (!allowed.has(fieldName) || fieldName === "order_number") {
            return;
        }
        this.optionalActiveFields[fieldName] = !this.optionalActiveFields[fieldName];
        const columns = this.trucalcPreferences.order.filter(
            (name) => name === "order_number" || this.optionalActiveFields[name]
        );
        this.trucalcPreferences.columns = columns;
        const generation = ++this.trucalcUiGeneration;
        this.render();
        this._queuePreferenceMutation("save_visibility", { columns }, generation);
    }

    moveTrucalcColumn(fieldName, delta) {
        if (!this.trucalcPreferences || fieldName === "order_number") {
            return;
        }
        const order = [...this.trucalcPreferences.order];
        const index = order.indexOf(fieldName);
        const target = Math.max(1, Math.min(order.length - 1, index + delta));
        if (index < 1 || target === index) {
            return;
        }
        order.splice(index, 1);
        order.splice(target, 0, fieldName);
        this._saveTrucalcColumnOrder(order);
    }

    onTrucalcColumnDrop({ element, previous, next }) {
        const fieldName = element.dataset.name;
        if (!fieldName || fieldName === "order_number" || !this.trucalcPreferences) {
            return;
        }
        const order = this.trucalcPreferences.order.filter(
            (name) => name !== fieldName
        );
        const previousName = previous?.dataset?.name;
        const nextName = next?.dataset?.name;
        let target = order.length;
        if (previousName && order.includes(previousName)) {
            target = order.indexOf(previousName) + 1;
        } else if (nextName && order.includes(nextName)) {
            target = order.indexOf(nextName);
        }
        target = Math.max(1, Math.min(order.length, target));
        order.splice(target, 0, fieldName);
        this._saveTrucalcColumnOrder(order);
    }

    _saveTrucalcColumnOrder(order) {
        if (!this.trucalcPreferences || order[0] !== "order_number") {
            return;
        }
        this.trucalcPreferences.order = [...order];
        const selected = new Set(this.trucalcPreferences.columns);
        this.trucalcPreferences.columns = order.filter((name) => selected.has(name));
        const generation = ++this.trucalcUiGeneration;
        this.render();
        this._syncOpenTrucalcColumnMenu(order);
        this._queuePreferenceMutation("save_order", { order }, generation);
    }

    _syncOpenTrucalcColumnMenu(order) {
        // Dropdown content is rendered through a portal.  A renderer refresh
        // updates the table immediately, but an already-open portal retains its
        // existing child order.  Keep the accessible up/down controls visually
        // in step with the same order that drag-and-drop and persistence use.
        const container = this.trucalcColumnOrderRef.el;
        if (!container) {
            return;
        }
        const items = new Map(
            [...container.querySelectorAll(":scope > .o_trucalc_column_order_item")]
                .map((item) => [item.dataset.name, item])
        );
        for (const [index, name] of order.entries()) {
            const item = items.get(name);
            if (item) {
                container.append(item);
                const [up, down] = item.querySelectorAll(
                    ".o_trucalc_column_move_controls button"
                );
                if (up) {
                    up.disabled = index <= 1;
                }
                if (down) {
                    down.disabled = index === 0 || index >= order.length - 1;
                }
            }
        }
    }

    toggleOptionalFieldGroup(groupId) {
        const fieldNames = this.allColumns
            .filter(
                (column) =>
                    column.type === "field" &&
                    column.relatedPropertyField?.id === groupId
            )
            .map((column) => column.name);
        if (!fieldNames.length) {
            return;
        }
        const active = !fieldNames.every((name) => this.optionalActiveFields[name]);
        for (const fieldName of fieldNames) {
            if (active !== this.optionalActiveFields[fieldName]) {
                this.toggleOptionalField(fieldName);
            }
        }
    }

    onTrucalcColumnResizeStart(event, fieldName) {
        if (!this.trucalcPreferences || this.trucalcPreferenceLoadFailed) {
            this.columnWidths.onStartResize(event);
            return;
        }
        window.addEventListener(
            "pointerup",
            () => {
                requestAnimationFrame(() => {
                    requestAnimationFrame(() => this._saveExplicitWidth(fieldName));
                });
            },
            { once: true }
        );
        this.columnWidths.onStartResize(event);
    }

    _saveExplicitWidth(fieldName) {
        const header = this.tableRef.el?.querySelector(
            `thead th[data-name="${CSS.escape(fieldName)}"]`
        );
        if (!header || !this.trucalcPreferences) {
            return;
        }
        const minimum = this.trucalcPreferences.minimum_width || 80;
        const maximum = this.trucalcPreferences.maximum_width || 1200;
        const width = Math.max(
            minimum,
            Math.min(maximum, Math.round(header.getBoundingClientRect().width))
        );
        const widths = { ...this.trucalcPreferences.widths, [fieldName]: width };
        this.trucalcPreferences.widths = widths;
        const generation = ++this.trucalcUiGeneration;
        this._scheduleExplicitWidths();
        this._queuePreferenceMutation("save_widths", { widths }, generation);
    }

    resetTrucalcColumnWidths() {
        if (!this.trucalcPreferences || this.trucalcPreferenceLoadFailed) {
            this._notifyPreferencesUnavailable();
            return;
        }
        this.trucalcPreferences.widths = {};
        const generation = ++this.trucalcUiGeneration;
        this.columnWidths.resetWidths();
        this._clearExplicitWidthStyles();
        this._queuePreferenceMutation("reset_widths", {}, generation);
    }

    resetTrucalcColumnOrder() {
        if (!this.trucalcPreferences || this.trucalcPreferenceLoadFailed) {
            this._notifyPreferencesUnavailable();
            return;
        }
        const selected = new Set(this.trucalcPreferences.columns);
        this.trucalcPreferences.order = [
            ...this.trucalcPreferences.default_order,
        ];
        this.trucalcPreferences.columns = this.trucalcPreferences.order.filter(
            (name) => selected.has(name)
        );
        const generation = ++this.trucalcUiGeneration;
        this.render();
        this._queuePreferenceMutation("reset_order", {}, generation);
    }

    restoreTrucalcColumnDefaults() {
        if (!this.trucalcPreferences || this.trucalcPreferenceLoadFailed) {
            this._notifyPreferencesUnavailable();
            return;
        }
        this.trucalcPreferences.columns = [
            ...this.trucalcPreferences.default_columns,
        ];
        this.trucalcPreferences.order = [
            ...this.trucalcPreferences.default_order,
        ];
        this.trucalcPreferences.widths = {};
        for (const column of this.allColumns) {
            if (column.type === "field" && column.optional) {
                this.optionalActiveFields[column.name] =
                    this.trucalcPreferences.columns.includes(column.name);
            }
        }
        const generation = ++this.trucalcUiGeneration;
        this.columnWidths.resetWidths();
        this._clearExplicitWidthStyles();
        this.render();
        this._queuePreferenceMutation("restore_defaults", {}, generation);
    }

    _queuePreferenceMutation(operation, values, generation) {
        const queueEpoch = this.trucalcQueueEpoch;
        this.trucalcMutationQueue = this.trucalcMutationQueue.then(async () => {
            if (
                !this.trucalcPreferences
                || queueEpoch !== this.trucalcQueueEpoch
            ) {
                return;
            }
            const expectedRevision = this.trucalcPreferences.revision;
            try {
                const result = await this.orm.call(
                    "res.users",
                    "trucalc_update_internal_order_list_preferences",
                    [expectedRevision, operation],
                    values
                );
                const authoritative = this._clonePreferences(result.preferences);
                this.trucalcConfirmedPreferences = authoritative;
                if (result.conflict) {
                    this.trucalcQueueEpoch++;
                    this.trucalcUiGeneration++;
                    this._applyAuthoritativePreferences(authoritative);
                    this.trucalcNotification.add(
                        "Your Orders columns changed in another session. The latest saved settings were loaded.",
                        { type: "warning" }
                    );
                } else if (generation === this.trucalcUiGeneration) {
                    this._applyAuthoritativePreferences(authoritative);
                } else {
                    this.trucalcPreferences.revision = authoritative.revision;
                }
            } catch (error) {
                this.trucalcQueueEpoch++;
                this.trucalcUiGeneration++;
                if (this.trucalcConfirmedPreferences) {
                    this._applyAuthoritativePreferences(
                        this._clonePreferences(this.trucalcConfirmedPreferences)
                    );
                }
                this.trucalcNotification.add(
                    "Your Orders column change was not saved. The last confirmed settings were restored.",
                    { type: "danger" }
                );
            }
        });
    }

    _applyAuthoritativePreferences(preferences) {
        this.trucalcPreferences = this._clonePreferences(preferences);
        for (const column of this.allColumns) {
            if (column.type === "field" && column.optional) {
                this.optionalActiveFields[column.name] =
                    this.trucalcPreferences.columns.includes(column.name);
            }
        }
        this.render();
        this._scheduleExplicitWidths();
    }

    _scheduleExplicitWidths() {
        if (this.trucalcApplyFrame !== null) {
            cancelAnimationFrame(this.trucalcApplyFrame);
        }
        if (this.trucalcApplyTimer !== null) {
            clearTimeout(this.trucalcApplyTimer);
        }
        this.trucalcApplyFrame = requestAnimationFrame(() => {
            this.trucalcApplyFrame = null;
            this._applyExplicitWidths();
        });
        // The native list hook has a trailing ResizeObserver pass at 200ms.
        // Reapply only saved explicit widths after that native computation settles.
        this.trucalcApplyTimer = setTimeout(() => {
            this.trucalcApplyTimer = null;
            this._applyExplicitWidths();
        }, 260);
    }

    _applyExplicitWidths() {
        const table = this.tableRef.el;
        if (!table || !this.trucalcPreferences) {
            return;
        }
        let tableWidth = table.getBoundingClientRect().width;
        for (const [fieldName, width] of Object.entries(
            this.trucalcPreferences.widths
        )) {
            const header = table.querySelector(
                `thead th[data-name="${CSS.escape(fieldName)}"]`
            );
            if (header) {
                tableWidth += width - header.getBoundingClientRect().width;
                const pixels = `${width}px`;
                header.style.width = pixels;
                header.style.minWidth = pixels;
                header.style.maxWidth = pixels;
            }
        }
        if (Object.keys(this.trucalcPreferences.widths).length) {
            table.style.width = `${Math.ceil(tableWidth)}px`;
        }
    }

    _clearExplicitWidthStyles() {
        const table = this.tableRef.el;
        if (!table) {
            return;
        }
        for (const header of table.querySelectorAll("thead th[data-name]")) {
            header.style.removeProperty("width");
            header.style.removeProperty("min-width");
            header.style.removeProperty("max-width");
        }
    }

    _notifyPreferencesUnavailable() {
        this.trucalcNotification.add(
            "Orders column preferences are temporarily unavailable. No change was saved.",
            { type: "warning" }
        );
    }
}

registry.category("views").add("trucalc_internal_order_list", {
    ...listView,
    Renderer: InternalOrderListRenderer,
});
