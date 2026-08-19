/**
 * The two ways to write a dispatch.
 *
 * Markdown stays the only stored form. "Formatted" mode renders it to HTML with
 * the same server pipeline the site publishes with, lets you edit that directly,
 * and converts it back to Markdown when you leave. Charts and images are single
 * uneditable blocks that are put back exactly as they were written, so moving
 * between the modes never reformats data or rewrites an image tag.
 *
 * Switching back only rewrites the Markdown if you actually changed something —
 * a look at the formatted view leaves your text alone, punctuation and all.
 */
(function () {
  "use strict";

  var form = document.getElementById("article-form");
  if (!form || typeof window.TurndownService === "undefined" || !window.AgoraMarkdown) return;

  var textarea = document.getElementById("body_markdown");
  var panes = document.getElementById("editor-panes");
  var richPane = document.getElementById("rich-pane");
  var richBody = document.getElementById("rich-body");
  var richStatus = document.getElementById("rich-status");
  var toggles = document.querySelectorAll("[data-mode-button]");
  var previewUrl = form.dataset.previewUrl;
  var csrfMeta = document.querySelector('meta[name="csrf-token"]');
  var csrfToken = csrfMeta ? csrfMeta.getAttribute("content") : "";

  if (!textarea || !richPane || !richBody) return;

  var MODE_KEY = "agora:editor-mode";
  var mode = "markdown";
  var richDirty = false;
  var loading = false;

  // ------------------------------------------------------------ conversion

  var converter = window.AgoraMarkdown.createConverter(window.TurndownService);

  function toMarkdown() {
    return converter.toMarkdown(richBody.innerHTML);
  }

  // ----------------------------------------------------------- mode switch

  function setStatus(message) {
    if (richStatus) richStatus.textContent = message || "";
  }

  function markButtons() {
    Array.prototype.forEach.call(toggles, function (button) {
      var active = button.dataset.modeButton === mode;
      button.setAttribute("aria-pressed", active ? "true" : "false");
      button.classList.toggle("bg-near", active);
      button.classList.toggle("text-off", active);
      button.classList.toggle("text-near/50", !active);
    });
  }

  var toolbar = document.getElementById("rich-toolbar");

  function remember() {
    try {
      window.localStorage.setItem(MODE_KEY, mode);
    } catch (error) {
      /* private browsing: the preference simply does not stick */
    }
  }

  function show(node, visible) {
    if (!node) return;
    node.classList.toggle("hidden", !visible);
    node.classList.toggle("flex", visible);
  }

  function showMarkdown() {
    panes.classList.remove("is-rich");
    show(richPane, false);
    show(toolbar, false);
    mode = "markdown";
    markButtons();
    remember();
  }

  function showRich() {
    panes.classList.add("is-rich");
    show(richPane, true);
    show(toolbar, true);
    mode = "rich";
    markButtons();
    remember();
  }

  function enterRich() {
    if (loading) return;
    loading = true;
    setStatus("Formatting…");
    showRich();

    fetch(previewUrl, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrfToken },
      body: JSON.stringify({ markdown: textarea.value }),
      credentials: "same-origin",
    })
      .then(function (response) {
        if (!response.ok) throw new Error("Could not format the text.");
        return response.json();
      })
      .then(function (payload) {
        richBody.innerHTML = payload.html || "<p><br></p>";
        lockBlocks();
        ensureEdges();
        if (window.AgoraCharts) window.AgoraCharts.renderAll(richBody);
        richDirty = false;
        setStatus("");
      })
      .catch(function () {
        // Never strand someone in an empty formatted view; their text is safe
        // in the Markdown pane either way.
        setStatus("Could not format the text — staying in Markdown.");
        showMarkdown();
      })
      .then(function () {
        loading = false;
      });
  }

  function leaveRich() {
    // Only rewrite the Markdown if the formatted view was actually edited.
    // Otherwise a glance at it would quietly reformat everything.
    if (richDirty) {
      textarea.value = toMarkdown();
      textarea.dispatchEvent(new Event("input", { bubbles: true }));
    }
    showMarkdown();
  }

  var ATOMIC = "figure.chart, figure.figure, .chart-error";

  function emptyParagraph() {
    var paragraph = document.createElement("p");
    paragraph.innerHTML = "<br>";
    return paragraph;
  }

  function putCaretIn(node) {
    var range = document.createRange();
    range.selectNodeContents(node);
    range.collapse(true);
    var selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
  }

  /**
   * Keep somewhere to type at both ends of the document.
   *
   * A chart or image is uneditable, so when one is the first or last thing in
   * the article there is no position for the caret above or below it and the
   * text simply cannot be continued. These spacers are empty paragraphs, which
   * the converter drops, so they never reach the Markdown.
   */
  function ensureEdges() {
    if (!richBody.firstElementChild) {
      richBody.appendChild(emptyParagraph());
      return;
    }
    if (richBody.firstElementChild.matches(ATOMIC)) {
      richBody.insertBefore(emptyParagraph(), richBody.firstElementChild);
    }
    if (richBody.lastElementChild.matches(ATOMIC)) {
      richBody.appendChild(emptyParagraph());
    }
  }

  /** Charts and images are atomic: editable as blocks, not as their innards. */
  function lockBlocks() {
    Array.prototype.forEach.call(
      richBody.querySelectorAll("figure.chart, figure.figure, .chart-error"),
      function (node) {
        node.setAttribute("contenteditable", "false");
        node.setAttribute(
          "title",
          node.classList.contains("figure")
            ? "Switch to Markdown to change this image"
            : "Click to change this chart"
        );
      }
    );
  }

  Array.prototype.forEach.call(toggles, function (button) {
    button.addEventListener("click", function () {
      var wanted = button.dataset.modeButton;
      if (wanted === mode) return;
      if (wanted === "rich") enterRich();
      else leaveRich();
    });
  });

  richBody.addEventListener("input", function () {
    richDirty = true;
  });

  // Clicking the empty space under the article should start a paragraph there,
  // which is the only way to get past a chart or image sitting at the very end.
  richBody.addEventListener("mousedown", function (event) {
    if (event.target !== richBody) return;
    event.preventDefault();

    var last = richBody.lastElementChild;
    if (last && !last.matches(ATOMIC)) {
      // Carry on at the end of what is already there rather than stacking up
      // empty paragraphs every time someone clicks the margin.
      var range = document.createRange();
      range.selectNodeContents(last);
      range.collapse(false);
      var selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      return;
    }

    var paragraph = emptyParagraph();
    richBody.appendChild(paragraph);
    putCaretIn(paragraph);
  });

  // Whatever mode is open, the form always posts Markdown.
  form.addEventListener("submit", function () {
    if (mode === "rich" && richDirty) {
      textarea.value = toMarkdown();
    }
  });

  // ----------------------------------------------------------- chart dialog

  var chartDialog = document.getElementById("chart-dialog");
  var chartSource = document.getElementById("chart-source");
  var chartPreview = document.getElementById("chart-dialog-preview");
  var chartTitle = document.getElementById("chart-dialog-title");
  var chartRemove = document.getElementById("chart-remove");
  var editing = null; // the figure being changed, or null when adding
  var savedRange = null;
  var chartTimer = null;

  var EXAMPLE_CHART =
    "type: line\n" +
    "title: Members by year\n" +
    "x: [2023, 2024, 2025, 2026]\n" +
    "series:\n" +
    "  - name: Members\n" +
    "    data: [143000, 198000, 241000, 268000]";

  /** Render one fence through the server, so the dialog shows the real thing. */
  function renderFence(source) {
    return fetch(previewUrl, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrfToken },
      body: JSON.stringify({ markdown: "```chart\n" + source + "\n```" }),
      credentials: "same-origin",
    })
      .then(function (response) {
        if (!response.ok) throw new Error("Could not draw that chart.");
        return response.json();
      })
      .then(function (payload) {
        return payload.html || "";
      });
  }

  function refreshChartPreview() {
    renderFence(chartSource.value)
      .then(function (html) {
        chartPreview.innerHTML = html;
        if (window.AgoraCharts) window.AgoraCharts.renderAll(chartPreview);
      })
      .catch(function (error) {
        chartPreview.textContent = error.message;
      });
  }

  function openChartDialog(figure) {
    if (!chartDialog || !chartSource) return;
    editing = figure || null;

    // Remember where the caret was; opening the dialog takes the selection away.
    var selection = window.getSelection();
    savedRange =
      selection && selection.rangeCount && richBody.contains(selection.anchorNode)
        ? selection.getRangeAt(0).cloneRange()
        : null;

    chartSource.value = editing ? editing.getAttribute("data-chart-source") || "" : EXAMPLE_CHART;
    chartTitle.textContent = editing ? "Change this chart" : "Add a chart";
    chartRemove.classList.toggle("hidden", !editing);
    refreshChartPreview();

    if (typeof chartDialog.showModal === "function") chartDialog.showModal();
    else chartDialog.setAttribute("open", "");
    chartSource.focus();
  }

  function closeChartDialog() {
    if (typeof chartDialog.close === "function") chartDialog.close();
    else chartDialog.removeAttribute("open");
    editing = null;
    savedRange = null;
  }

  function insertChart() {
    renderFence(chartSource.value).then(function (html) {
      var holder = document.createElement("div");
      holder.innerHTML = html;
      var block = holder.firstElementChild;
      if (!block) return;

      if (editing && editing.parentNode) {
        editing.parentNode.replaceChild(block, editing);
      } else if (savedRange) {
        savedRange.collapse(false);
        savedRange.insertNode(block);
        if (block.parentNode && !block.nextElementSibling) {
          block.parentNode.insertBefore(emptyParagraph(), block.nextSibling);
        }
      } else {
        richBody.appendChild(block);
      }

      lockBlocks();
      ensureEdges();
      if (window.AgoraCharts) window.AgoraCharts.renderAll(richBody);
      richDirty = true;
      closeChartDialog();

      // Put the caret after the chart so typing continues below it.
      var next = block.nextElementSibling;
      if (next && !next.matches(ATOMIC)) putCaretIn(next);
    });
  }

  if (chartDialog) {
    chartSource.addEventListener("input", function () {
      window.clearTimeout(chartTimer);
      chartTimer = window.setTimeout(refreshChartPreview, 400);
    });
    document.getElementById("chart-insert").addEventListener("click", insertChart);
    document.getElementById("chart-cancel").addEventListener("click", closeChartDialog);
    chartRemove.addEventListener("click", function () {
      if (editing && editing.parentNode) {
        editing.parentNode.removeChild(editing);
        ensureEdges();
        richDirty = true;
      }
      closeChartDialog();
    });

    // A chart is not editable inline, so a click on one opens it here instead.
    richBody.addEventListener("click", function (event) {
      var figure = event.target.closest ? event.target.closest("figure.chart, .chart-error") : null;
      if (!figure || !richBody.contains(figure)) return;
      event.preventDefault();
      openChartDialog(figure.classList.contains("chart") ? figure : null);
    });
  }

  // --------------------------------------------------------------- toolbar

  function selectedBlock() {
    var selection = window.getSelection();
    if (!selection || !selection.anchorNode) return null;
    var node = selection.anchorNode;
    while (node && node !== richBody) {
      if (node.nodeType === 1 && /^(H2|H3|H4|P|BLOCKQUOTE|LI|PRE)$/.test(node.nodeName)) return node;
      node = node.parentNode;
    }
    return null;
  }

  function run(command, value) {
    richBody.focus();
    document.execCommand(command, false, value || null);
    richDirty = true;
  }

  function toggleBlock(tag) {
    var current = selectedBlock();
    var already = current && current.nodeName === tag;
    run("formatBlock", already ? "p" : tag);
  }

  function wrapInline(before, after) {
    var selection = window.getSelection();
    if (!selection || selection.isCollapsed) return;
    var text = selection.toString();
    run("insertText", before + text + after);
  }

  var actions = {
    bold: function () {
      run("bold");
    },
    italic: function () {
      run("italic");
    },
    h2: function () {
      toggleBlock("H2");
    },
    h3: function () {
      toggleBlock("H3");
    },
    quote: function () {
      toggleBlock("BLOCKQUOTE");
    },
    ul: function () {
      run("insertUnorderedList");
    },
    ol: function () {
      run("insertOrderedList");
    },
    code: function () {
      // execCommand has no inline-code command; backticks survive the round trip.
      wrapInline("`", "`");
    },
    link: function () {
      var selection = window.getSelection();
      if (!selection || selection.isCollapsed) {
        setStatus("Select the words the link should cover first.");
        return;
      }
      var url = window.prompt("Link to (https://…)", "https://");
      if (!url) return;
      if (!/^(https?:|mailto:)/i.test(url)) {
        setStatus("Links must start with https:// or mailto:");
        return;
      }
      setStatus("");
      run("createLink", url);
    },
    unlink: function () {
      run("unlink");
    },
    chart: function () {
      openChartDialog(null);
    },
  };

  Array.prototype.forEach.call(document.querySelectorAll("[data-rich-action]"), function (button) {
    button.addEventListener("mousedown", function (event) {
      event.preventDefault(); // keep the selection while the button takes focus
    });
    button.addEventListener("click", function () {
      var action = actions[button.dataset.richAction];
      if (action) action();
    });
  });

  // Ctrl/Cmd-B and -I already work through execCommand's own handling; Enter
  // inside a heading should drop back to a paragraph rather than making another.
  richBody.addEventListener("keydown", function (event) {
    if (event.key !== "Enter" || event.shiftKey) return;
    var block = selectedBlock();
    if (block && /^H[234]$/.test(block.nodeName)) {
      window.setTimeout(function () {
        var now = selectedBlock();
        if (now && /^H[234]$/.test(now.nodeName)) document.execCommand("formatBlock", false, "p");
      }, 0);
    }
  });

  // --------------------------------------------------------------- opening

  markButtons();
  var saved;
  try {
    saved = window.localStorage.getItem(MODE_KEY);
  } catch (error) {
    saved = null;
  }
  // Formatted is the way in for most people; Markdown is the deliberate choice.
  // The markup starts in Markdown so the editor still works without JavaScript.
  if (saved !== "markdown") enterRich();
})();
