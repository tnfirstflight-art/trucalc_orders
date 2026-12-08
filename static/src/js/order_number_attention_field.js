/** @odoo-module **/

import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { CharField, charField } from "@web/views/fields/char/char_field";


class OrderNumberAttentionField extends CharField {
    static template = "trucalc_orders.OrderNumberAttentionField";

    setup() {
        super.setup();
        this.action = useService("action");
    }

    get attentionLabel() {
        return this.props.record.data.engagement_action_required_label || "";
    }

    async openDeadlineWizard() {
        const { record } = this.props;
        await this.action.doActionButton({
            type: "object",
            name: "action_open_no_bids_received_wizard",
            resModel: record.resModel,
            resId: record.resId,
            context: { ...record.context },
            onClose: () => record.model.load(),
        });
    }
}

registry.category("fields").add("trucalc_order_number_attention", {
    ...charField,
    component: OrderNumberAttentionField,
});
