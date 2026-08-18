/** Assembly design tokens, carried over from designs/assembly.html. */
module.exports = {
  content: [
    "./app/templates/**/*.html",
    "./app/static/js/**/*.js",
    // Some markup (chart figures, image figures) is generated in Python.
    "./app/**/*.py",
  ],
  theme: {
    extend: {
      colors: {
        near: "#0f0f0f",
        off: "#fbfbf9",
        volt: { DEFAULT: "#003399", light: "#6c9bff" },
      },
      fontFamily: {
        sans: ['"Archivo"', "system-ui", "sans-serif"],
      },
    },
  },
  plugins: [],
};
