/** @odoo-module **/
// Step 8 / assignment 22+ browser flows (EN and AR): reports, Live Monitoring, W-05 reject. Selectors use field
// names, view types and button names, so the same tours run in English and Arabic.
import { registry } from "@web/core/registry";

const tours = registry.category("web_tour.tours");

tours.add("dist_report_daily", {
    test: true,
    steps: () => [
        { content: "RPT-01 list has the day's product row", trigger: '.o_list_view .o_data_row td[name="product_id"]:contains(UI Water)', isCheck: true },
        { content: "Opening column shown", trigger: '.o_list_view th[data-name="opening_qty"]', isCheck: true },
        { content: "Switch to pivot", trigger: '.o_switch_view.o_pivot', run: "click" },
        { content: "Pivot rendered", trigger: '.o_pivot table', isCheck: true },
    ],
});

tours.add("dist_monitoring", {
    test: true,
    steps: () => [
        { content: "Card of the open distributor-day", trigger: '.o_kanban_record:contains(UI ops a)', isCheck: true },
        { content: "Open Van stock from the card", trigger: '.o_kanban_record:contains(UI ops a) button[name="action_open_van_stock"]', run: "click" },
        { content: "RPT-02 rows for the van", trigger: '.o_list_view .o_data_row td[name="vehicle_id"]:contains(UI Van A)', isCheck: true },
    ],
});

tours.add("dist_retailer_reject", {
    test: true,
    steps: () => [
        { content: "Reject", trigger: 'button[name="action_reject"]', run: "click" },
        { content: "Mode radio shown", trigger: '.o_field_widget[name="mode"] input[type="radio"]', isCheck: true },
        { content: "Confirm Deactivate", trigger: 'button[name="action_confirm"]', run: "click" },
        { content: "Archived ribbon shown", trigger: 'body:not(:has(.o_dialog)) .o_form_view .ribbon', isCheck: true },
        { content: "Reject button gone", trigger: '.o_form_view:not(:has(button[name="action_reject"]))', isCheck: true },
    ],
});

tours.add("dist_map", {
    test: true,
    steps: () => [
        { content: "Leaflet map rendered from the bundled library", trigger: '.o_dist_map_canvas.leaflet-container', isCheck: true },
        { content: "Attribution shown", trigger: '.leaflet-control-attribution:contains(OpenStreetMap)', isCheck: true },
        { content: "Legend shown", trigger: '.o_dist_map_legend', isCheck: true },
        { content: "Document without GPS counted", trigger: '.o_dist_map_missing', isCheck: true },
        { content: "Point of the pre-invoice", trigger: '.leaflet-interactive.o_dist_map_pre_invoice', run: "click" },
        { content: "Popup with the document", trigger: '.o_dist_map_popup:contains(PI/)', isCheck: true },
        { content: "Open the record", trigger: '.o_dist_map_open', run: "click" },
        { content: "Pre-invoice form opened", trigger: '.o_form_view .o_field_widget[name="retailer_id"]', isCheck: true },
    ],
});

tours.add("dist_map_no_tiles", {
    test: true,
    steps: () => [
        { content: "Map rendered", trigger: '.o_dist_map_canvas.leaflet-container', isCheck: true },
        { content: "Unavailable tiles reported", trigger: '.o_dist_map_tiles_unavailable', isCheck: true },
        { content: "Points still shown", trigger: '.leaflet-interactive.o_dist_map_pre_invoice', isCheck: true },
    ],
});

tours.add("dist_open_in_map", {
    test: true,
    steps: () => [
        { content: "Open in map from the pre-invoice", trigger: 'button[name="action_open_in_map"]', run: "click" },
        { content: "Map centred with the document's popup open", trigger: '.o_dist_map_popup:contains(PI/)', isCheck: true },
    ],
});
