/** @odoo-module **/
// SDD-13 / FR-MAP-01/02/03 / FR-UI-05: distribution map client action. Leaflet is bundled in the add-on
// (static/lib/leaflet, loaded from Odoo on demand); tiles come from the configurable Part 07 URL. Points are the
// GPS stamps the server returns for records the user may read; close points are clustered on screen.
import { Component, onMounted, onWillStart, onWillUnmount, useRef, useState } from "@odoo/owl";
import { loadCSS, loadJS } from "@web/core/assets";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";

const LIB = "/dist_van_sales/static/lib/leaflet/";
const COLORS = { pre_invoice: "#1f77b4", collection: "#2ca02c" };
const CLUSTER_PX = 40;

export class DistMapAction extends Component {
    static template = "dist_van_sales.DistMapAction";
    static props = ["*"];

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.mapRef = useRef("map");
        this.state = useState({
            options: { business_days: [], distributors: [], regions: [] },
            filters: { business_day_id: false, distributor_id: false, region_id: false, kind: false },
            count: 0, missing: 0, tilesUnavailable: false,
        });
        this.points = [];
        this.markers = new Map();
        // FR-SAL-08: "Open in map" passes the document to centre on
        this.focus = (this.props.action && this.props.action.params && this.props.action.params.focus) || null;
        onWillStart(async () => {
            await loadCSS(LIB + "leaflet.css");
            await loadJS(LIB + "leaflet.js");
            const options = await this.orm.call("dist.map", "dist_map_options", []);
            this.state.options = options;
            this.state.filters.business_day_id = (this.focus && this.focus.business_day_id) || options.default_business_day_id || false;
        });
        onMounted(() => this.mountMap());
        onWillUnmount(() => {
            if (this.map) {
                this.map.off();
                this.map.remove();
                this.map = null;
            }
        });
    }

    get L() {
        return window.L;
    }

    mountMap() {
        const L = this.L;
        L.Icon.Default.imagePath = LIB + "images/";
        // no zoom/fade animations: an animation still running when the user leaves the screen breaks Leaflet's cleanup
        this.map = L.map(this.mapRef.el, { center: [33.5, 36.3], zoom: 7, zoomAnimation: false, fadeAnimation: false,
                                           markerZoomAnimation: false });
        const tiles = L.tileLayer(this.state.options.tile_url, {
            attribution: this.state.options.attribution, maxZoom: 19,
        });
        tiles.on("tileerror", () => { this.state.tilesUnavailable = true; });
        tiles.addTo(this.map);
        this.layer = L.layerGroup().addTo(this.map);
        this.map.on("zoomend", () => this.render_points());
        this.addLegend();
        this.reload();
    }

    addLegend() {
        const L = this.L;
        const legend = L.control({ position: "bottomleft" });
        legend.onAdd = () => {
            const div = L.DomUtil.create("div", "o_dist_map_legend bg-white p-2 border rounded");
            for (const [kind, label] of [["pre_invoice", _t("Pre-invoice")], ["collection", _t("Collection")]]) {
                const row = L.DomUtil.create("div", "", div);
                const dot = L.DomUtil.create("span", "o_dist_map_dot me-1", row);
                dot.style.background = COLORS[kind];
                row.appendChild(document.createTextNode(label));
            }
            return div;
        };
        legend.addTo(this.map);
    }

    async reload() {
        const f = this.state.filters;
        const result = await this.orm.call("dist.map", "dist_map_points", [], {
            business_day_id: f.business_day_id || false, distributor_id: f.distributor_id || false,
            region_id: f.region_id || false, kind: f.kind || false,
        });
        if (!this.map) {
            return;   // the screen was closed while loading
        }
        this.points = result.points;
        this.state.count = result.points.length;
        this.state.missing = result.missing;
        this.render_points();
        const focus = this.focus;
        if (focus && focus.lat !== undefined) {
            this.focus = null;
            this.map.setView([focus.lat, focus.lng], 16, { animate: false });     // re-renders the points (zoomend)
            this.render_points();
            const marker = this.markers.get(`${focus.model}:${focus.id}`);
            if (marker) {
                marker.openPopup();
            }
        } else if (this.points.length) {
            this.map.fitBounds(this.L.latLngBounds(this.points.map((p) => [p.lat, p.lng])), { padding: [30, 30], maxZoom: 15, animate: false });
        }
    }

    /** Grid clustering in screen pixels (FR-UI-05): points closer than CLUSTER_PX share one marker. */
    render_points() {
        if (!this.map) {
            return;
        }
        const L = this.L;
        this.layer.clearLayers();
        this.markers = new Map();
        const cells = new Map();
        for (const p of this.points) {
            const px = this.map.latLngToLayerPoint([p.lat, p.lng]);
            const key = `${Math.floor(px.x / CLUSTER_PX)}:${Math.floor(px.y / CLUSTER_PX)}`;
            if (!cells.has(key)) {
                cells.set(key, []);
            }
            cells.get(key).push(p);
        }
        for (const group of cells.values()) {
            if (group.length === 1) {
                const p = group[0];
                const marker = L.circleMarker([p.lat, p.lng], {
                    radius: 7, color: COLORS[p.kind], fillColor: COLORS[p.kind], fillOpacity: 0.8,
                    className: `o_dist_map_point o_dist_map_${p.kind}`,
                });
                marker.bindPopup(() => this.popup(p));
                marker.addTo(this.layer);
                this.markers.set(`${p.model}:${p.id}`, marker);
            } else {
                const lat = group.reduce((s, p) => s + p.lat, 0) / group.length;
                const lng = group.reduce((s, p) => s + p.lng, 0) / group.length;
                const icon = L.divIcon({
                    html: `<span>${group.length}</span>`, className: "o_dist_map_cluster", iconSize: [32, 32],
                });
                const marker = L.marker([lat, lng], { icon });
                marker.on("click", () => this.map.setView([lat, lng], Math.min(this.map.getZoom() + 2, 19), { animate: false }));
                marker.addTo(this.layer);
            }
        }
    }

    /** FR-MAP-02: document name, retailer, amount, time and a link to the record (built without HTML strings). */
    popup(p) {
        const div = document.createElement("div");
        div.className = "o_dist_map_popup";
        div.dir = "auto";
        const title = document.createElement("strong");
        title.textContent = p.name;
        div.appendChild(title);
        for (const text of [p.retailer, p.amount_display, p.time]) {
            const line = document.createElement("div");
            line.textContent = text;
            div.appendChild(line);
        }
        const link = document.createElement("a");
        link.href = "#";
        link.className = "o_dist_map_open";
        link.textContent = _t("Open");
        link.addEventListener("click", (ev) => {
            ev.preventDefault();
            this.action.doAction({ type: "ir.actions.act_window", res_model: p.model, res_id: p.id,
                                   views: [[false, "form"]], target: "current" });
        });
        div.appendChild(link);
        return div;
    }

    onFilter(name, ev) {
        const value = ev.target.value;
        this.state.filters[name] = name === "kind" ? (value || false) : (parseInt(value) || false);
        this.reload();
    }
}

registry.category("actions").add("dist_van_sales.map", DistMapAction);
