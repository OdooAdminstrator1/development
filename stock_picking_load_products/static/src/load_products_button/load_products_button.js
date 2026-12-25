/** @odoo-module **/

import { Component, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { standardWidgetProps } from "@web/views/widgets/standard_widget_props";

/**
 * A regular object button would save the transfer first. This one only changes a
 * non-stored field, so the server onchange fills the lines of the unsaved form.
 */
export class LoadProductsButton extends Component {
    static template = "stock_picking_load_products.LoadProductsButton";
    static props = { ...standardWidgetProps };

    setup() {
        this.state = useState({ loading: false });
    }

    get isVisible() {
        return !this.props.record.resId;
    }

    get isDisabled() {
        return this.state.loading || !this.props.record.data.location_id;
    }

    async onClick() {
        if (this.isDisabled) {
            return;
        }
        this.state.loading = true;
        try {
            await this.props.record.update({ load_products_trigger: true });
        } finally {
            this.state.loading = false;
        }
    }
}

registry.category("view_widgets").add("load_products_button", {
    component: LoadProductsButton,
});
