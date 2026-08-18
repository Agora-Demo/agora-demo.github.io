/**
 * The split-pane editor: live preview, drag-and-drop uploads, chart insertion.
 *
 * The preview calls the same render pipeline the publish step uses, so what
 * shows here is what readers get.
 */
(function () {
  "use strict";

  var form = document.getElementById("article-form");
  if (!form) return;

  var textarea = document.getElementById("body_markdown");
  var preview = document.getElementById("preview");
  var previewStatus = document.getElementById("preview-status");
  var uploadStatus = document.getElementById("upload-status");
  var editorPane = document.getElementById("editor-pane");
  var titleField = document.getElementById("title");

  var previewUrl = form.dataset.previewUrl;
  var uploadUrl = form.dataset.uploadUrl;
  var csrfMeta = document.querySelector('meta[name="csrf-token"]');
  var csrfToken = csrfMeta ? csrfMeta.getAttribute("content") : "";

  var previewTimer = null;
  var inFlight = false;
  var pending = false;
  var lastRendered = textarea.value;
  var dirty = false;

  function setStatus(node, message) {
    if (node) node.textContent = message;
  }

  function destroyCharts() {
    if (typeof window.Chart === "undefined") return;
    Array.prototype.forEach.call(preview.querySelectorAll("canvas"), function (canvas) {
      var existing = window.Chart.getChart(canvas);
      if (existing) existing.destroy();
    });
  }

  function renderPreview() {
    if (inFlight) {
      pending = true;
      return;
    }
    var markdown = textarea.value;
    if (markdown === lastRendered) return;

    inFlight = true;
    setStatus(previewStatus, "Updating…");

    fetch(previewUrl, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrfToken },
      body: JSON.stringify({ markdown: markdown }),
      credentials: "same-origin",
    })
      .then(function (response) {
        if (!response.ok) throw new Error("Preview failed");
        return response.json();
      })
      .then(function (payload) {
        destroyCharts();
        preview.innerHTML = payload.html;
        if (window.AgoraCharts) window.AgoraCharts.renderAll(preview);
        lastRendered = markdown;
        setStatus(previewStatus, "");
      })
      .catch(function () {
        setStatus(previewStatus, "Preview unavailable — your text is safe, saving still works.");
      })
      .then(function () {
        inFlight = false;
        if (pending) {
          pending = false;
          renderPreview();
        }
      });
  }

  function schedulePreview() {
    window.clearTimeout(previewTimer);
    previewTimer = window.setTimeout(renderPreview, 400);
  }

  textarea.addEventListener("input", function () {
    dirty = true;
    schedulePreview();
  });
  if (titleField) {
    titleField.addEventListener("input", function () {
      dirty = true;
    });
  }

  // ---------------------------------------------------------------- inserting

  function insertAtCursor(text) {
    var start = textarea.selectionStart;
    var end = textarea.selectionEnd;
    var before = textarea.value.slice(0, start);
    var after = textarea.value.slice(end);
    // Images and charts are block-level: give them their own blank lines.
    var prefix = before && !before.endsWith("\n\n") ? (before.endsWith("\n") ? "\n" : "\n\n") : "";
    var suffix = after.startsWith("\n") ? "" : "\n";

    textarea.value = before + prefix + text + suffix + after;
    var caret = (before + prefix + text).length;
    textarea.selectionStart = textarea.selectionEnd = caret;
    textarea.focus();
    dirty = true;
    schedulePreview();
  }

  var chartButton = document.getElementById("insert-chart");
  if (chartButton) {
    chartButton.addEventListener("click", function () {
      insertAtCursor(
        "```chart\n" +
          "type: line\n" +
          "title: Members by year\n" +
          "x: [2022, 2023, 2024, 2025]\n" +
          "series:\n" +
          "  - name: Members\n" +
          "    data: [96000, 143000, 198000, 241000]\n" +
          "```"
      );
    });
  }

  // ----------------------------------------------------------------- uploads

  function uploadFile(file) {
    var body = new FormData();
    body.append("file", file);
    body.append("alt", "");

    setStatus(uploadStatus, "Uploading " + file.name + "…");

    return fetch(uploadUrl, {
      method: "POST",
      headers: { "X-CSRFToken": csrfToken },
      body: body,
      credentials: "same-origin",
    })
      .then(function (response) {
        return response.json().then(function (payload) {
          if (!response.ok) throw new Error(payload.error || "Upload failed.");
          return payload;
        });
      })
      .then(function (payload) {
        insertAtCursor(payload.snippet);
        setStatus(
          uploadStatus,
          payload.reused
            ? "That image was already in the library — inserted it."
            : "Inserted " + payload.filename + ". Replace the alt text in the brackets."
        );
      })
      .catch(function (error) {
        setStatus(uploadStatus, error.message);
      });
  }

  function uploadAll(files) {
    var images = Array.prototype.filter.call(files, function (file) {
      return file.type.indexOf("image/") === 0;
    });
    if (!images.length) {
      setStatus(uploadStatus, "Only images can be uploaded here.");
      return;
    }
    images.reduce(function (chain, file) {
      return chain.then(function () {
        return uploadFile(file);
      });
    }, Promise.resolve());
  }

  ["dragenter", "dragover"].forEach(function (name) {
    editorPane.addEventListener(name, function (event) {
      event.preventDefault();
      editorPane.classList.add("is-dropping");
    });
  });
  ["dragleave", "drop"].forEach(function (name) {
    editorPane.addEventListener(name, function (event) {
      event.preventDefault();
      if (name === "dragleave" && editorPane.contains(event.relatedTarget)) return;
      editorPane.classList.remove("is-dropping");
    });
  });
  editorPane.addEventListener("drop", function (event) {
    if (event.dataTransfer && event.dataTransfer.files.length) {
      uploadAll(event.dataTransfer.files);
    }
  });

  textarea.addEventListener("paste", function (event) {
    var items = event.clipboardData && event.clipboardData.files;
    if (items && items.length) {
      event.preventDefault();
      uploadAll(items);
    }
  });

  // ------------------------------------------------------- leaving unsaved

  form.addEventListener("submit", function () {
    dirty = false;
  });

  window.addEventListener("beforeunload", function (event) {
    if (!dirty) return;
    event.preventDefault();
    event.returnValue = "";
  });

  if (textarea.value && !preview.innerHTML.trim()) {
    lastRendered = "";
    renderPreview();
  } else if (window.AgoraCharts) {
    window.AgoraCharts.renderAll(preview);
  }
})();
