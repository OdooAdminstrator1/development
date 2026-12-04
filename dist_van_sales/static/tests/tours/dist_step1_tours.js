/** @odoo-module **/
// Step-1 form workflows (supervisor review 09, L-VIEW-18, FR-SET-01/03). Selectors use field
// names and menu xml ids, so the same tours run in English and Arabic.
import { registry } from "@web/core/registry";

const openSettings = [
    {
        content: "Open Distribution › Configuration",
        trigger: '[data-menu-xmlid="dist_van_sales.menu_dist_configuration"]',
        run: "click",
    },
    {
        content: "Open Settings",
        trigger: '[data-menu-xmlid="dist_van_sales.menu_dist_settings"]',
        run: "click",
    },
    {
        content: "Settings screen is shown",
        trigger: '.o_field_widget[name="dist_max_open_days"] input',
        isCheck: true,  // a step without run on an input would type "Test" (Odoo 17 default)
    },
];

registry.category("web_tour.tours").add("dist_settings_save", {
    test: true,
    steps: () => [
        ...openSettings,
        { content: "Set max open days", trigger: '.o_field_widget[name="dist_max_open_days"] input', run: "text 5" },
        { content: "Set warning hours", trigger: '.o_field_widget[name="dist_unsynced_warning_hours"] input', run: "text 24" },
        { content: "Save", trigger: 'button[name="action_save"]', run: "click" },
        { content: "Dialog closed", trigger: "body:not(:has(.modal))", isCheck: true },
        ...openSettings,
        {
            content: "Reopened screen shows the saved value",
            trigger: '.o_field_widget[name="dist_max_open_days"] input',
            run: function () {
                const value = document.querySelector('.modal .o_field_widget[name="dist_max_open_days"] input').value;
                if (value !== "5") {
                    console.error("saved value not shown: " + value);
                }
            },
        },
    ],
});

registry.category("web_tour.tours").add("dist_settings_error", {
    test: true,
    steps: () => [
        ...openSettings,
        { content: "Invalid value", trigger: '.o_field_widget[name="dist_max_open_days"] input', run: "text 40" },
        { content: "Save", trigger: 'button[name="action_save"]', run: "click" },
        { content: "Validation error is shown", trigger: ".modal-body:contains(31)", isCheck: true },
    ],
});

registry.category("web_tour.tours").add("dist_config_create", {
    test: true,
    steps: () => [
        { content: "New configuration", trigger: ".o_list_button_add", run: "click" },
        { content: "Warehouse field", trigger: '.o_field_widget[name="warehouse_id"] input', run: "text Dist UI WH" },
        { content: "Pick warehouse", trigger: '.o_field_widget[name="warehouse_id"] .dropdown-item:contains(Dist UI WH)', run: "click" },
        { content: "Save", trigger: ".o_form_button_save", run: "click" },
        { content: "Saved: record name in the breadcrumb", trigger: ".o_breadcrumb .active:contains(Dist UI WH)", isCheck: true },
        { content: "Not initialized: Initialize offered", trigger: 'button[name="action_initialize"]', isCheck: true },
    ],
});

registry.category("web_tour.tours").add("dist_config_initialize", {
    test: true,
    steps: () => [
        { content: "Initialize", trigger: 'button[name="action_initialize"]', run: "click" },
        { content: "Notification", trigger: ".o_notification", isCheck: true },
        { content: "Back to the list", trigger: ".o_breadcrumb .breadcrumb-item a", run: "click" },
        { content: "Reopen the configuration", trigger: ".o_data_row td:contains(Dist UI WH)", run: "click" },
        {
            content: "Route is shown and Initialize is no longer offered",
            trigger: '.o_form_view:not(:has(button[name="action_initialize"])) .o_field_widget[name="delivery_route_id"]:contains(Distribution Delivery: DUI)',
            isCheck: true,
        },
    ],
});

registry.category("web_tour.tours").add("dist_config_problem", {
    test: true,
    steps: () => [
        { content: "Problem banner is shown", trigger: '.alert-warning .o_field_widget[name="coherence_issues"]', isCheck: true },
        { content: "Initialize is not offered (it cannot repair existing records)", trigger: '.o_form_view:not(:has(button[name="action_initialize"]))', isCheck: true },
    ],
});
