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
        if (window.AgoraCharts) window.AgoraCharts.renderAll(richBody);
        richDirty = false;
        setStatus("");
      })
      .catch(function (error) {
        setStatus(error.message + " Staying in Markdown.");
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

  /** Charts and images are atomic: editable as blocks, not as their innards. */
  function lockBlocks() {
    Array.prototype.forEach.call(
      richBody.querySelectorAll("figure.chart, figure.figure, .chart-error"),
      function (node) {
        node.setAttribute("contenteditable", "false");
        node.setAttribute("title", "Switch to Markdown to edit this");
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

  // Whatever mode is open, the form always posts Markdown.
  form.addEventListener("submit", function () {
    if (mode === "rich" && richDirty) {
      textarea.value = toMarkdown();
    }
  });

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
  if (saved === "rich") enterRich();
})();
