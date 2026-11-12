import js from "@eslint/js";
import reactHooks from "eslint-plugin-react-hooks";
import globals from "globals";
import tseslint from "typescript-eslint";

export default tseslint.config(
  { ignores: ["node_modules", "dist", "test-results", "playwright-report", "screenshots"] },
  js.configs.recommended,
  ...tseslint.configs.strict,
  { files: ["**/*.{js,mjs}"], languageOptions: { globals: { ...globals.node } } },
  {
    files: ["**/*.{ts,tsx}"],
    languageOptions: { globals: { ...globals.browser, ...globals.node } },
    plugins: { "react-hooks": reactHooks },
    rules: {
      ...reactHooks.configs.recommended.rules,
      "no-console": ["error", { allow: ["warn", "error"] }],
      // The money rule: decimal strings must never pass through JS floats.
      "no-restricted-globals": ["error", { name: "parseFloat", message: "Use src/lib/decimal.ts" }],
      "no-restricted-properties": [
        "error",
        { object: "Number", property: "parseFloat", message: "Use src/lib/decimal.ts" },
      ],
      "no-eval": "error",
      "no-implied-eval": "error",
    },
  },
);
