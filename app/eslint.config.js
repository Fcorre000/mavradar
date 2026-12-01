// https://docs.expo.dev/guides/using-eslint/
const { defineConfig } = require('eslint/config');
const expoConfig = require("eslint-config-expo/flat");

module.exports = defineConfig([
  expoConfig,
  {
    ignores: ["dist/*"],
  },
  {
    // expo-notifications 58's build puts each `export` after a comment on the same line, so
    // eslint-plugin-import reads it as a non-module and finds no exports. tsc still checks them.
    settings: {
      "import/ignore": ["node_modules[\\\\/]+@?react-native", "node_modules[\\\\/]+expo-notifications"],
    },
  },
]);
