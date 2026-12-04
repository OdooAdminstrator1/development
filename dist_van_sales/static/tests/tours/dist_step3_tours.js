/** @odoo-module **/
// Step-3 and vehicle follow-up form workflows (FR-BD-01, W-01 FR-LD-01..05, FR-STK-05/07,
// W-02 FR-VEH-05/09, FR-VEH-04 refusal). Selectors use field and button names, so they run in EN and AR.
import { registry } from "@web/core/registry";

const tours = registry.category("web_tour.tours");

const m2o = (field, text) => [
    { content: `${field}: type`, trigger: `.o_field_widget[name="${field}"] input`, run: `text ${text}` },
    { content: `${field}: pick`, trigger: `.o_field_widget[name="${field}"] .dropdown-item:contains(${text})`, run: "click" },
];

tours.add("dist_bd_open", {
    test: true,
    steps: () => [
        { content: "Business Day form opened for today", trigger: '.o_form_view .o_field_widget[name="name"]:contains(BD-)', isCheck: true },
        { content: "Distributor-days smart button", trigger: 'button[name="action_open_distributor_days"]', isCheck: true },
    ],
});

tours.add("dist_topup", {
    test: true,
    steps: () => [
        { content: "Top-up", trigger: 'button[name="action_topup"]', run: "click" },
        { content: "Suggested line (template 10 − van 3)", trigger: '.o_data_row td[name="quantity"]:contains(7)', isCheck: true },
        { content: "Create load transfer", trigger: 'button[name="action_confirm"]', run: "click" },
        { content: "Load transfer linked to the day", trigger: '.o_form_view .o_field_widget[name="dist_distributor_day_id"]:contains(BD-)', isCheck: true },
        { content: "Distribution kind shown", trigger: '.o_form_view .o_field_widget[name="dist_transfer_kind"]', isCheck: true },
    ],
});

tours.add("dist_damaged_report", {
    test: true,
    steps: () => [
        { content: "Report damaged/lost", trigger: 'button[name="action_report_damaged"]', run: "click" },
        ...m2o("product_id", "UI Water"),
        { content: "Reason: type", trigger: '.o_field_widget[name="dist_scrap_reason_ids"] input', run: "text UI Broken" },
        { content: "Reason: pick", trigger: '.o_field_widget[name="dist_scrap_reason_ids"] .dropdown-item:contains(UI Broken)', run: "click" },
        { content: "Save draft", trigger: ".o_form_button_save", run: "click" },
        { content: "Linked to the day", trigger: '.o_field_widget[name="dist_distributor_day_id"]:contains(BD-)', isCheck: true },
        { content: "Back to the day", trigger: '.o_breadcrumb .breadcrumb-item a:contains(BD-)', run: "click" },
        { content: "Draft scrap listed on the day", trigger: '.o_field_widget[name="scrap_ids"] .o_data_row', isCheck: true },
    ],
});

tours.add("dist_w02_unassign", {
    test: true,
    steps: () => [
        { content: "Reassign", trigger: 'button[name="action_open_reassign"]', run: "click" },
        { content: "Mode field shown", trigger: '.o_field_widget[name="mode"]', isCheck: true },
        { content: "Confirm (nobody = unassign)", trigger: 'button[name="action_confirm"]', run: "click" },
        { content: "Dialog closed, chatter note posted", trigger: 'body:not(:has(.modal)) .o-mail-Message', isCheck: true },
    ],
});

tours.add("dist_home_warehouse_refused", {
    test: true,
    steps: () => [
        ...m2o("home_warehouse_id", "Dist UI Ops Second"),
        { content: "Save", trigger: ".o_form_button_save", run: "click" },
        { content: "Zero-stock refusal names the vehicle", trigger: ".modal-body:contains(UI Van A)", isCheck: true },
        { content: "Close the error", trigger: ".modal-footer .btn-primary", run: "click" },
        { content: "Discard the change", trigger: ".o_form_button_cancel", run: "click" },
        { content: "Back on the form without a dialog", trigger: 'body:not(:has(.modal)) .o_form_view', isCheck: true },
    ],
});

tours.add("dist_warehouse_count", {
    test: true,
    steps: () => [
        { content: "Count van", trigger: 'button[name="action_count_van"]', run: "click" },
        { content: "Counted quantity cell", trigger: '.o_data_row td[name="inventory_quantity"]', run: "click" },
        { content: "Type 2", trigger: '.o_data_row .o_field_widget[name="inventory_quantity"] input', run: "text 2" },
        { content: "Save the count", trigger: ".o_list_button_save", run: "click" },
        { content: "Count saved", trigger: "body:not(:has(.o_list_button_save))", isCheck: true },
        { content: "Counted by shown", trigger: '.o_data_row td[name="dist_counted_by_id"]:contains(dist_ui_ops_adm)', isCheck: true },
        { content: "Apply van count from the van list", trigger: 'button[name="action_dist_apply_van_count_from_list"]', run: "click" },
        { content: "Line 3 → 2", trigger: '.o_data_row td[name="counted_qty"]:contains(2.00)', isCheck: true },
        { content: "Apply", trigger: 'button[name="action_confirm"]', run: "click" },
        { content: "Applied, back on the van list", trigger: 'body:not(:has(.modal)) .o_list_view', isCheck: true },
    ],
});

tours.add("dist_handover_count", {
    test: true,
    steps: () => [
        { content: "Reassign", trigger: 'button[name="action_open_reassign"]', run: "click" },
        { content: "Handover count mode", trigger: '.o_field_widget[name="mode"] .o_radio_item:eq(1) input', run: "click" },
        { content: "Counted cell", trigger: '.o_field_widget[name="line_ids"] .o_data_row td[name="counted_qty"]', run: "click" },
        { content: "Type 1", trigger: '.o_field_widget[name="line_ids"] .o_data_row .o_field_widget[name="counted_qty"] input', run: "text 1" },
        { content: "Confirm", trigger: 'button[name="action_confirm"]', run: "click" },
        { content: "Dialog closed", trigger: 'body:not(:has(.modal)) .o_form_view', isCheck: true },
    ],
});
