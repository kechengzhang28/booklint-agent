import { h } from "vue";
import DefaultTheme from "vitepress/theme";
import type { Theme } from "vitepress";
import MermaidLightbox from "./MermaidLightbox.vue";
import "./custom.css";

export default {
  extends: DefaultTheme,
  async enhanceApp() {
    if (!import.meta.env.SSR) {
      const [{ default: mermaid }, { default: elkLayouts }] = await Promise.all([
        import("mermaid"),
        import("@mermaid-js/layout-elk"),
      ]);
      mermaid.registerLayoutLoaders(elkLayouts);
    }
  },
  Layout() {
    return h(DefaultTheme.Layout, null, {
      "layout-bottom": () => h(MermaidLightbox),
    });
  },
} satisfies Theme;
