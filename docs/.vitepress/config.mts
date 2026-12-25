import { defineConfig } from "vitepress";

export default defineConfig({
  lang: "zh-CN",
  title: "booklint-agent",
  description: "本地 EPUB 检查与修复应用文档",
  base: "/booklint-agent/",
  themeConfig: {
    search: {
      provider: "local",
    },
    nav: [
      { text: "快速开始", link: "/getting-started" },
      { text: "工具与接口", link: "/tools" },
      { text: "架构", link: "/architecture" },
    ],
    sidebar: [
      {
        text: "文档",
        items: [
          { text: "部署与开发启动", link: "/getting-started" },
          { text: "HTTP 接口与只读工具", link: "/tools" },
          { text: "后端与项目架构", link: "/architecture" },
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
});
