/**
 * Assembly chart theme.
 *
 * Writers supply only datapoints; every chart on the site is drawn with this
 * one theme so dispatches stay visually consistent. Reads the validated payload
 * the server put on `figure[data-chart]`, and never trusts it for markup.
 *
 * If Chart.js fails to load, nothing here runs and the server-rendered data
 * table stays visible — the numbers are always readable.
 */
(function () {
  "use strict";

  var NEAR = "#0f0f0f";
  var OFF = "#fbfbf9";
  var VOLT = "#003399";

  // Lead with volt, then colours that stay legible on the off-white ground.
  var PALETTE = [VOLT, NEAR, "#6c9bff", "#7d7d76", "#00206b", "#b0b0a8"];

  var FONT = '"Archivo", system-ui, sans-serif';
  var GRID = "rgba(15, 15, 15, 0.12)";
  var MUTED = "rgba(15, 15, 15, 0.55)";

  function colorAt(index) {
    return PALETTE[index % PALETTE.length];
  }

  function withAlpha(hex, alpha) {
    var value = hex.replace("#", "");
    var r = parseInt(value.substring(0, 2), 16);
    var g = parseInt(value.substring(2, 4), 16);
    var b = parseInt(value.substring(4, 6), 16);
    return "rgba(" + r + ", " + g + ", " + b + ", " + alpha + ")";
  }

  function datasets(spec) {
    return spec.series.map(function (series, index) {
      var color = colorAt(index);
      var base = {
        label: series.name,
        data: series.data,
        borderColor: color,
        backgroundColor: color,
        borderWidth: 2,
      };

      if (spec.type === "line" || spec.type === "area") {
        base.tension = 0;
        base.pointRadius = series.data.length > 40 ? 0 : 3;
        base.pointHoverRadius = 5;
        base.pointBackgroundColor = color;
        base.fill = spec.type === "area" ? "origin" : false;
        if (spec.type === "area") {
          base.backgroundColor = withAlpha(color, 0.14);
        }
      } else if (spec.type === "scatter") {
        base.pointRadius = 4;
        base.pointHoverRadius = 6;
        base.showLine = false;
      } else if (spec.type === "donut") {
        base.backgroundColor = series.data.map(function (_, i) {
          return colorAt(i);
        });
        base.borderColor = OFF;
        base.borderWidth = 2;
      }
      return base;
    });
  }

  function axis(title, isCategory) {
    return {
      title: title
        ? { display: true, text: title, color: MUTED, font: { family: FONT, size: 11, weight: "600" } }
        : { display: false },
      grid: {
        color: GRID,
        drawTicks: false,
        // Category axes read better without vertical rules behind the bars.
        display: !isCategory,
      },
      border: { color: GRID },
      ticks: {
        color: MUTED,
        font: { family: FONT, size: 11 },
        padding: 8,
      },
    };
  }

  function options(spec) {
    var multi = spec.series.length > 1;
    var isDonut = spec.type === "donut";

    var config = {
      responsive: true,
      maintainAspectRatio: false,
      animation: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? false : { duration: 400 },
      interaction: { mode: "nearest", intersect: false },
      plugins: {
        legend: {
          display: multi || isDonut,
          position: "bottom",
          align: "start",
          labels: {
            color: NEAR,
            boxWidth: 10,
            boxHeight: 10,
            font: { family: FONT, size: 11, weight: "600" },
            padding: 16,
          },
        },
        tooltip: {
          backgroundColor: NEAR,
          titleColor: OFF,
          bodyColor: OFF,
          titleFont: { family: FONT, size: 12, weight: "700" },
          bodyFont: { family: FONT, size: 12 },
          padding: 10,
          cornerRadius: 0,
          displayColors: multi || isDonut,
        },
      },
    };

    if (!isDonut) {
      config.scales = {
        x: axis(spec.xLabel, spec.type !== "scatter"),
        y: axis(spec.yLabel, false),
      };
      if (spec.stacked) {
        config.scales.x.stacked = true;
        config.scales.y.stacked = true;
      }
    } else {
      config.cutout = "62%";
    }
    return config;
  }

  function chartType(type) {
    if (type === "area") return "line";
    if (type === "donut") return "doughnut";
    return type;
  }

  function render(figure) {
    if (figure.dataset.chartRendered === "true") return;

    var spec;
    try {
      spec = JSON.parse(figure.getAttribute("data-chart"));
    } catch (error) {
      return; // Leave the data table in place.
    }
    if (!spec || !spec.series || !spec.series.length) return;

    var holder = figure.querySelector(".chart-canvas");
    if (!holder) return;

    var canvas = document.createElement("canvas");
    canvas.setAttribute("role", "img");
    canvas.setAttribute(
      "aria-label",
      (spec.title ? spec.title + ". " : "") + spec.type + " chart. The same figures follow as a table."
    );
    holder.innerHTML = "";
    holder.appendChild(canvas);

    new window.Chart(canvas.getContext("2d"), {
      type: chartType(spec.type),
      data: { labels: spec.labels, datasets: datasets(spec) },
      options: options(spec),
    });

    figure.dataset.chartRendered = "true";
    // Hides the table visually; it stays in the accessibility tree.
    figure.classList.add("chart-ready");
  }

  function renderAll(root) {
    if (typeof window.Chart === "undefined") return;
    var scope = root || document;
    Array.prototype.forEach.call(scope.querySelectorAll("figure.chart"), render);
  }

  window.AgoraCharts = { renderAll: renderAll };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () {
      renderAll();
    });
  } else {
    renderAll();
  }
})();
