/* Shared Leaflet behavior for the dashboard preview and full company map. */
(function () {
  "use strict";

  function readPoints(element) {
    const node = document.getElementById(element.dataset.pointsId || "");
    if (!node) return [];
    try { return JSON.parse(node.textContent || "[]"); }
    catch (_) { return []; }
  }

  function popupContent(point) {
    const box = document.createElement("div");
    box.className = "map-popup";
    const title = document.createElement("strong");
    title.textContent = point.name || "Företag";
    box.appendChild(title);

    const place = [point.street_address, point.location, point.county].filter(Boolean).join(" · ");
    if (place) {
      const location = document.createElement("div");
      location.textContent = "📍 " + place;
      box.appendChild(location);
    }
    const total = Number(point.signal_count || 0) + Number(point.opportunity_count || 0);
    const summary = document.createElement("div");
    summary.textContent = total + (total === 1 ? " kopplad signal/träff" : " kopplade signaler/träffar");
    box.appendChild(summary);

    if (point.coordinate_precision === "approximate") {
      const approximate = document.createElement("small");
      approximate.textContent = "Ungefärlig ortspunkt";
      box.appendChild(approximate);
    }
    if (point.categories && point.categories.length) {
      const categories = document.createElement("small");
      categories.textContent = point.categories.join(" · ");
      box.appendChild(categories);
    }
    const link = document.createElement("a");
    link.href = point.profile_path || ("/foretag/" + encodeURIComponent(point.id));
    link.textContent = "Öppna företagsprofil →";
    box.appendChild(link);
    return box;
  }

  function popupForGroup(group) {
    if (group.length === 1) return popupContent(group[0]);
    const box = document.createElement("div");
    box.className = "map-popup";
    const title = document.createElement("strong");
    title.textContent = group.length + " företag vid samma punkt";
    box.appendChild(title);
    const list = document.createElement("ul");
    list.className = "map-popup-list";
    group.forEach(function (point) {
      const item = document.createElement("li");
      const link = document.createElement("a");
      link.href = point.profile_path || ("/foretag/" + encodeURIComponent(point.id));
      link.textContent = point.name || "Företag";
      item.appendChild(link);
      const placeText = [point.street_address, point.location, point.county].filter(Boolean).join(" · ");
      if (placeText) {
        const place = document.createElement("small");
        place.textContent = placeText;
        item.appendChild(place);
      }
      list.appendChild(item);
    });
    box.appendChild(list);
    return box;
  }

  function groupByPoint(points) {
    const groups = new Map();
    points.forEach(function (point) {
      // Exact/coincident town points are shown as one numbered marker to avoid
      // stacking icons on top of each other. The popup lists every company.
      const key = Number(point.latitude).toFixed(5) + "," + Number(point.longitude).toFixed(5);
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(point);
    });
    return Array.from(groups.values());
  }

  function createGroupMarker(group) {
    const point = group[0];
    const options = group.length > 1 ? {
      icon: L.divIcon({
        className: "lia-map-cluster",
        html: "<span>" + group.length + "</span>",
        iconSize: [38, 38],
        iconAnchor: [19, 19]
      })
    } : {};
    return L.marker([point.latitude, point.longitude], options).bindPopup(popupForGroup(group));
  }

  function initMap(element, points, mini) {
    if (!window.L || !element) return null;
    const map = L.map(element, {
      scrollWheelZoom: !mini,
      zoomControl: true,
      preferCanvas: true
    }).setView([62.0, 15.0], mini ? 4 : 4.7);

    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      minZoom: 3,
      maxZoom: 19,
      referrerPolicy: "strict-origin-when-cross-origin",
      attribution: '© <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener noreferrer">OpenStreetMap contributors</a>'
    }).addTo(map);

    const layer = L.layerGroup().addTo(map);
    if (mini) {
      const markers = [];
      groupByPoint(points).forEach(function (group) {
        const marker = createGroupMarker(group).addTo(layer);
        markers.push(marker);
      });
      if (markers.length === 1) map.setView(markers[0].getLatLng(), 6);
      else if (markers.length > 1) {
        map.fitBounds(L.featureGroup(markers).getBounds().pad(0.12), { maxZoom: 7 });
      }
      window.setTimeout(function () { map.invalidateSize(); }, 120);
      return { map: map, layer: layer };
    }

    const search = document.getElementById("map-search");
    const county = document.getElementById("map-county");
    const category = document.getElementById("map-category");
    const status = document.getElementById("map-status");
    const results = document.getElementById("map-results");
    const empty = document.getElementById("map-empty");
    const count = document.getElementById("map-visible-count");
    const markersById = new Map();

    function filteredPoints() {
      const term = (search.value || "").trim().toLocaleLowerCase("sv-SE");
      const countyValue = county.value;
      const categoryValue = category.value;
      const statusValue = status.value;
      return points.filter(function (point) {
        const searchable = [point.name, point.website, point.street_address, point.location, point.county]
          .filter(Boolean).join(" ").toLocaleLowerCase("sv-SE");
        return (!term || searchable.includes(term))
          && (!countyValue || point.county === countyValue)
          && (!categoryValue || (point.categories || []).includes(categoryValue))
          && (!statusValue || (point.statuses || []).includes(statusValue));
      });
    }

    function drawResults() {
      const visible = filteredPoints();
      layer.clearLayers();
      markersById.clear();
      results.replaceChildren();
      groupByPoint(visible).forEach(function (group) {
        const marker = createGroupMarker(group).addTo(layer);
        group.forEach(function (point) { markersById.set(String(point.id), marker); });
      });
      visible.forEach(function (point) {
        const marker = markersById.get(String(point.id));
        const li = document.createElement("li");
        const button = document.createElement("button");
        button.type = "button";
        button.className = "map-result-button";
        const name = document.createElement("strong");
        name.textContent = point.name || "Företag";
        const place = document.createElement("span");
        place.textContent = [point.street_address, point.location, point.county].filter(Boolean).join(" · ") || "Plats ej angiven";
        button.append(name, place);
        button.addEventListener("click", function () {
          map.setView([point.latitude, point.longitude], Math.max(map.getZoom(), 10));
          if (marker) marker.openPopup();
        });
        li.appendChild(button);
        results.appendChild(li);
      });
      count.textContent = visible.length + " företag";
      empty.hidden = visible.length !== 0;
    }

    [search, county, category, status].forEach(function (control) {
      control.addEventListener(control === search ? "input" : "change", drawResults);
    });
    document.getElementById("map-reset").addEventListener("click", function () {
      search.value = ""; county.value = ""; category.value = ""; status.value = "";
      drawResults();
    });
    drawResults();
    const markers = Array.from(new Set(markersById.values()));
    if (markers.length === 1) map.setView(markers[0].getLatLng(), 6);
    else if (markers.length > 1) {
      map.fitBounds(L.featureGroup(markers).getBounds().pad(0.12), { maxZoom: 7 });
    }
    window.setTimeout(function () { map.invalidateSize(); }, 120);
    return { map: map, layer: layer };
  }

  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("[data-map-points]").forEach(function (element) {
      initMap(element, readPoints(element), element.dataset.mapMode === "mini");
    });
  });
})();
