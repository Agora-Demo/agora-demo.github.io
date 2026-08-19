/**
 * HTML back to Markdown, with the rules this site's content needs.
 *
 * Kept apart from the editor UI so the round trip can be exercised on its own:
 * Markdown rendered by the server, converted back here, must come out as the
 * same Markdown.
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) {
    module.exports = factory();
  } else {
    root.AgoraMarkdown = factory();
  }
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  /** @param TurndownService the constructor, however it was loaded. */
  function createConverter(TurndownService) {
    var turndown = new TurndownService({
      headingStyle: "atx",
      bulletListMarker: "-",
      codeBlockStyle: "fenced",
      emDelimiter: "*",
      strongDelimiter: "**",
      hr: "---",
      linkStyle: "inlined",
    });

    // Turndown pads list markers out to four columns ("-   item"). People write
    // "- item", and a round trip that reflowed every list would look like the
    // editor had rewritten the article. One space, and continuation lines that
    // line up under the text.
    turndown.addRule("listItem", {
      filter: "li",
      replacement: function (content, node, options) {
        var body = content
          .replace(/^\n+/, "")
          .replace(/\n+$/, "\n")
          .replace(/\n/gm, "\n  ");

        var prefix = options.bulletListMarker + " ";
        var parent = node.parentNode;
        if (parent.nodeName === "OL") {
          var start = parent.getAttribute("start");
          var index = Array.prototype.indexOf.call(parent.children, node);
          prefix = (start ? Number(start) + index : index + 1) + ". ";
        }
        return prefix + body + (node.nextSibling && !/\n$/.test(body) ? "\n" : "");
      },
    });

    // A chart is data, not prose: put the fence back exactly as written rather
    // than reformatting someone's numbers.
    turndown.addRule("chart", {
      filter: function (node) {
        return node.nodeName === "FIGURE" && node.classList.contains("chart");
      },
      replacement: function (_content, node) {
        return "\n\n```chart\n" + (node.getAttribute("data-chart-source") || "") + "\n```\n\n";
      },
    });

    // An image figure is one Markdown image. Its caption is the alt text, so
    // emitting the caption as well would duplicate every caption on every trip.
    turndown.addRule("figureImage", {
      filter: function (node) {
        return node.nodeName === "FIGURE" && node.classList.contains("figure");
      },
      replacement: function (_content, node) {
        var image = node.querySelector("img");
        if (!image) return "";
        return "\n\n![" + (image.getAttribute("alt") || "") + "](" +
               (image.getAttribute("src") || "") + ")\n\n";
      },
    });

    // The "this chart could not be drawn" note is our annotation, not the
    // writer's text; restore the fence they actually typed.
    turndown.addRule("chartError", {
      filter: function (node) {
        return node.nodeName === "DIV" && node.classList.contains("chart-error");
      },
      replacement: function (_content, node) {
        var source = node.querySelector("pre code");
        return source ? "\n\n```chart\n" + source.textContent + "\n```\n\n" : "";
      },
    });

    // The table a chart carries for readers without JavaScript is generated,
    // never authored — it must not reappear as a Markdown table.
    turndown.addRule("chartFallback", {
      filter: function (node) {
        return node.nodeName === "TABLE" && node.classList.contains("chart-fallback");
      },
      replacement: function () {
        return "";
      },
    });

    return {
      toMarkdown: function (html) {
        return turndown
          .turndown(html)
          // An empty paragraph — the spacer left after an inserted block —
          // converts to a line of spaces. Clear whitespace-only lines, but
          // leave trailing spaces that follow text, since two of those are a
          // deliberate hard line break.
          .replace(/^[ \t]+$/gm, "")
          .replace(/\n{3,}/g, "\n\n")
          .trim();
      },
    };
  }

  return { createConverter: createConverter };
});
