import { defineConfig } from "vitepress";
import { withMermaid } from "vitepress-plugin-mermaid";

const config = withMermaid(
  defineConfig({
    lang: "zh-CN",
    title: "booklint-agent",
    description: "本地 EPUB 检查与修复应用文档",
    base: "/booklint-agent/",
    mermaid: {
      theme: "neutral",
      layout: "elk",
      elk: {
        mergeEdges: false,
        nodePlacementStrategy: "NETWORK_SIMPLEX",
        keepEntryNodeOnTop: true,
      },
      flowchart: {
        htmlLabels: true,
        useMaxWidth: true,
        wrappingWidth: 420,
        curve: "rounded",
        subGraphTitleMargin: {
          top: 10,
          bottom: 14,
        },
        nodeSpacing: 56,
        rankSpacing: 52,
        padding: 20,
      },
    },
    themeConfig: {
      search: {
        provider: "local",
      },
      nav: [
        { text: "快速开始", link: "/getting-started" },
        { text: "接口与工具", link: "/reference/tools" },
        { text: "架构", link: "/architecture" },
        { text: "测试", link: "/testing" },
      ],
      sidebar: [
        {
          text: "入门",
          items: [
            { text: "快速开始", link: "/getting-started" },
            { text: "核心概念", link: "/concepts" },
          ],
        },
        {
          text: "使用指南",
          items: [
            { text: "端到端修复流程", link: "/guides/repair-workflow" },
            { text: "运维、备份与恢复", link: "/guides/operations" },
          ],
        },
        {
          text: "参考手册",
          items: [
            { text: "HTTP 接口", link: "/reference/http-api" },
            { text: "书库工具", link: "/reference/tools" },
            { text: "模型工具适配层", link: "/reference/agent-tools" },
          ],
        },
        {
          text: "架构与原理",
          items: [
            { text: "后端与项目架构", link: "/architecture" },
            { text: "Agent 调度与运行机制", link: "/design/agent-runtime" },
            { text: "EPUB 内核与版本存储", link: "/design/epub-and-storage" },
            { text: "测试与回归", link: "/testing" },
          ],
        },
      ],
      socialLinks: [
        {
          icon: "github",
          link: "https://github.com/kechengzhang28/booklint-agent",
        },
      ],
      outline: {
        label: "本页目录",
      },
      docFooter: {
        prev: "上一页",
        next: "下一页",
      },
      lastUpdated: {
        text: "最后更新",
      },
    },
  }),
);

// pnpm keeps Mermaid's transitive packages out of the root node_modules; pre-bundle direct deps.
config.vite = {
  ...config.vite,
  optimizeDeps: {
    ...config.vite?.optimizeDeps,
    include: ["mermaid", "@mermaid-js/layout-elk"],
  },
};

export default config;
