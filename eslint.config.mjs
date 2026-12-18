// ESLint for the frontend (CI runs `npm run lint` in the tests workflow).
// The rule set starts small on purpose, like ruff.toml: only checks that
// point at a real mistake. Widen it one rule per change, with the code made
// clean in the same change.
import js from "@eslint/js";
import globals from "globals";

export default [
  { ignores: ["frontend/vendor/**", "node_modules/**"] },
  {
    files: ["frontend/**/*.js"],
    languageOptions: {
      ecmaVersion: "latest",
      sourceType: "module",
      globals: {
        ...globals.browser,
        marked: "readonly",     // frontend/vendor/marked.min.js
        DOMPurify: "readonly",  // frontend/vendor/purify.min.js
      },
    },
    rules: {
      ...js.configs.recommended.rules,
      // Handlers get (value, el) from the action dispatcher whether they use
      // it or not, and `catch (_)` is how this code says "on purpose".
      "no-unused-vars": ["error", { args: "none", caughtErrors: "none" }],
      // Best-effort calls (storage in private mode, focus, vibrate) swallow
      // on purpose; an empty catch is the convention, an empty if/for is not.
      "no-empty": ["error", { allowEmptyCatch: true }],
    },
  },
  {
    files: ["frontend/sw.js"],
    languageOptions: { sourceType: "script", globals: globals.serviceworker },
  },
];
