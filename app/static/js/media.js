/** Media library: drop-to-upload and copy-the-snippet. */
(function () {
  "use strict";

  var dropzone = document.getElementById("dropzone");
  var status = document.getElementById("upload-status");
  var input = document.getElementById("file-input");
  var csrfMeta = document.querySelector('meta[name="csrf-token"]');
  var csrfToken = csrfMeta ? csrfMeta.getAttribute("content") : "";

  function setStatus(message) {
    if (status) status.textContent = message;
  }

  function uploadAll(files) {
    if (!dropzone) return;
    var images = Array.prototype.filter.call(files, function (file) {
      return file.type.indexOf("image/") === 0;
    });
    if (!images.length) {
      setStatus("Only images can be uploaded.");
      return;
    }

    var uploaded = 0;
    images
      .reduce(function (chain, file) {
        return chain.then(function () {
          setStatus("Uploading " + file.name + "…");
          var body = new FormData();
          body.append("file", file);
          return fetch(dropzone.dataset.uploadUrl, {
            method: "POST",
            headers: { "X-CSRFToken": csrfToken },
            body: body,
            credentials: "same-origin",
          })
            .then(function (response) {
              return response.json().then(function (payload) {
                if (!response.ok) throw new Error(payload.error || "Upload failed.");
                uploaded += 1;
              });
            })
            .catch(function (error) {
              setStatus(error.message);
            });
        });
      }, Promise.resolve())
      .then(function () {
        if (uploaded) {
          setStatus("Uploaded " + uploaded + ". Reloading…");
          window.location.reload();
        }
      });
  }

  if (dropzone) {
    ["dragenter", "dragover"].forEach(function (name) {
      dropzone.addEventListener(name, function (event) {
        event.preventDefault();
        dropzone.classList.add("is-dropping");
      });
    });
    ["dragleave", "drop"].forEach(function (name) {
      dropzone.addEventListener(name, function (event) {
        event.preventDefault();
        dropzone.classList.remove("is-dropping");
      });
    });
    dropzone.addEventListener("drop", function (event) {
      if (event.dataTransfer && event.dataTransfer.files.length) {
        uploadAll(event.dataTransfer.files);
      }
    });
  }

  if (input) {
    input.addEventListener("change", function () {
      if (input.files && input.files.length) uploadAll(input.files);
    });
  }

  Array.prototype.forEach.call(document.querySelectorAll(".copy-snippet"), function (button) {
    button.addEventListener("click", function () {
      var snippet = button.dataset.snippet;
      var done = function () {
        var original = button.textContent;
        button.textContent = "Copied";
        window.setTimeout(function () {
          button.textContent = original;
        }, 1500);
      };
      if (navigator.clipboard && window.isSecureContext) {
        navigator.clipboard.writeText(snippet).then(done);
      } else {
        var helper = document.createElement("textarea");
        helper.value = snippet;
        helper.setAttribute("readonly", "");
        helper.style.position = "absolute";
        helper.style.left = "-9999px";
        document.body.appendChild(helper);
        helper.select();
        document.execCommand("copy");
        document.body.removeChild(helper);
        done();
      }
    });
  });
})();
