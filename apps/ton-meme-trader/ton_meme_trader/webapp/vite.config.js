import { defineConfig } from "vite";

// Base is an absolute path so built asset URLs are `/assets/...` and resolve
// correctly under any route/hash in the browser and Telegram WebView.
export default defineConfig({
  base: "/",
});