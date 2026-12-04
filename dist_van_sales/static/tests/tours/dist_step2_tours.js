/** @odoo-module **/
// Step-2 master data workflows (L-VIEW-11…17, FR-REG-01, FR-DST-01, FR-VEH-01, DEC-102,
// FR-TPL-03, FR-RET-03, FR-DEV-02/03). Selectors use field names, so the tours run in EN and AR.
import { registry } from "@web/core/registry";

const tours = registry.category("web_tour.tours");

const m2o = (field, text) => [
    { content: `${field}: type`, trigger: `.o_field_widget[name="${field}"] input`, run: `text ${text}` },
    { content: `${field}: pick`, trigger: `.o_field_widget[name="${field}"] .dropdown-item:contains(${text})`, run: "click" },
];

tours.add("dist_region_create", {
    test: true,
    steps: () => [
        { content: "New region", trigger: ".o_list_button_add", run: "click" },
        { content: "Name", trigger: '.o_field_widget[name="name"] input', run: "text North UI" },
        { content: "Code", trigger: '.o_field_widget[name="code"] input', run: "text NUI" },
        { content: "Save", trigger: ".o_form_button_save", run: "click" },
        { content: "Saved", trigger: ".o_breadcrumb .active:contains(North UI)", isCheck: true },
    ],
});

tours.add("dist_w07_create", {
    test: true,
    steps: () => [
        { content: "Name", trigger: '.o_field_widget[name="name"] input', run: "text UI Distributor" },
        { content: "Login", trigger: '.o_field_widget[name="login"] input', run: "text ui_distributor" },
        { content: "Password", trigger: '.o_field_widget[name="password"] input', run: "text Initial1" },
        ...m2o("region_id", "Region UI"),
        { content: "Create account", trigger: 'button[name="action_create_account"]', run: "click" },
        { content: "Distributor form with code", trigger: '.o_form_view .o_field_widget[name="code"] input:propValueContains(D-)', isCheck: true },
    ],
});

tours.add("dist_vehicle_create", {
    test: true,
    steps: () => [
        { content: "New vehicle", trigger: ".o_list_button_add", run: "click" },
        { content: "Name", trigger: '.o_field_widget[name="name"] input', run: "text UI Van" },
        { content: "Plate", trigger: '.o_field_widget[name="plate_number"] input', run: "text UI-123" },
        ...m2o("home_warehouse_id", "Dist UI WH"),
        ...m2o("default_template_id", "UI template"),
        { content: "Save", trigger: ".o_form_button_save", run: "click" },
        { content: "Van location shown", trigger: '.o_field_widget[name="van_location_display"]:contains(DUI/Vehicles/UI-123)', isCheck: true },
    ],
});

tours.add("dist_vehicle_not_ready", {
    test: true,
    steps: () => [
        { content: "New vehicle", trigger: ".o_list_button_add", run: "click" },
        { content: "Name", trigger: '.o_field_widget[name="name"] input', run: "text UI Van 2" },
        { content: "Plate", trigger: '.o_field_widget[name="plate_number"] input', run: "text UI-456" },
        ...m2o("home_warehouse_id", "Dist UI Second"),
        ...m2o("default_template_id", "UI template"),
        { content: "Save", trigger: ".o_form_button_save", run: "click" },
        { content: "Error names the configuration", trigger: ".modal-body:contains(Dist UI Second)", isCheck: true },
        { content: "Discard the unsaved vehicle", trigger: ".modal-footer button:not(.btn-primary)", run: "click" },
        { content: "Back without a new vehicle", trigger: "body:not(:has(.modal))", isCheck: true },
    ],
});

tours.add("dist_template_carton", {
    test: true,
    steps: () => [
        { content: "New template", trigger: ".o_list_button_add", run: "click" },
        { content: "Name", trigger: '.o_field_widget[name="name"] input', run: "text Carton template" },
        { content: "Add line", trigger: ".o_field_x2many_list_row_add a", run: "click" },
        { content: "Product", trigger: '.o_data_row .o_field_widget[name="product_id"] input', run: "text UI Juice" },
        { content: "Pick product", trigger: '.o_field_widget[name="product_id"] .dropdown-item:contains(UI Juice)', run: "click" },
        { content: "Packaging", trigger: '.o_data_row .o_field_widget[name="packaging_id"] input', run: "text Carton" },
        { content: "Pick packaging", trigger: '.o_field_widget[name="packaging_id"] .dropdown-item:contains(Carton)', run: "click" },
        { content: "Packaging qty", trigger: '.o_data_row .o_field_widget[name="packaging_qty"] input', run: "text 2" },
        { content: "Save", trigger: ".o_form_button_save", run: "click" },
        { content: "Saved (record title replaces New)", trigger: ".o_breadcrumb .active:contains(Carton template)", isCheck: true },
        { content: "Quantity 48", trigger: '.o_data_row td[name="quantity"]:contains(48)', isCheck: true },
    ],
});

tours.add("dist_retailer_duplicate", {
    test: true,
    steps: () => [
        { content: "New retailer", trigger: ".o_list_button_add", run: "click" },
        { content: "Shop", trigger: '.o_field_widget[name="shop_name"] input', run: "text UI Shop" },
        { content: "Contact", trigger: '.o_field_widget[name="name"] input', run: "text UI Contact" },
        { content: "Phone", trigger: '.o_field_widget[name="phone"] input', run: "text 0955-123-456" },
        ...m2o("region_id", "Region UI"),
        { content: "Save", trigger: ".o_form_button_save", run: "click" },
        { content: "Saved with a code", trigger: ".o_breadcrumb .active:contains(RT-)", isCheck: true },
        { content: "Duplicate banner lists the other retailer", trigger: '.alert-warning .o_field_widget[name="duplicate_phone_ids"]:contains(UI Existing)', isCheck: true },
    ],
});

tours.add("dist_device_approve_block", {
    test: true,
    steps: () => [
        { content: "Approve", trigger: 'button[name="action_approve"]', run: "click" },
        { content: "Approved: Block offered", trigger: 'button[name="action_open_block"]', run: "click" },
        { content: "Reason", trigger: '.o_field_widget[name="reason"] input', run: "text Lost" },
        { content: "Block", trigger: 'button[name="action_block"]', run: "click" },
        { content: "Blocked: Unblock offered", trigger: '.o_form_view button[name="action_unblock"]', isCheck: true },
    ],
});
