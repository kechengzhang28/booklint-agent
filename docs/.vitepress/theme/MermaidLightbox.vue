<script setup lang="ts">
import { nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import { useRoute } from "vitepress";

const route = useRoute();
const dialogRef = ref<HTMLDialogElement | null>(null);

const open = ref(false);
const svgHtml = ref("");

let previousFocus: HTMLElement | null = null;
let observer: MutationObserver | null = null;

function enhanceDiagrams() {
  const containers = document.querySelectorAll<HTMLElement>(".vp-doc .mermaid");
  for (const el of containers) {
    if (!el.hasAttribute("tabindex")) el.setAttribute("tabindex", "0");
    if (!el.hasAttribute("role")) el.setAttribute("role", "button");
    if (!el.hasAttribute("aria-label")) el.setAttribute("aria-label", "查看大图");
  }
}

function prepareSvg(source: SVGSVGElement): string {
  const clone = source.cloneNode(true) as SVGSVGElement;
  const rect = source.getBoundingClientRect();
  if (!clone.getAttribute("viewBox") && rect.width > 0 && rect.height > 0) {
    clone.setAttribute("viewBox", `0 0 ${rect.width} ${rect.height}`);
  }
  clone.removeAttribute("style");
  clone.setAttribute("width", "100%");
  clone.setAttribute("height", "100%");
  clone.style.maxWidth = "none";
  clone.style.maxHeight = "none";
  return clone.outerHTML;
}

async function openFromContainer(container: Element) {
  const svg = container.querySelector("svg");
  if (!svg) return;
  previousFocus =
    document.activeElement instanceof HTMLElement
      ? document.activeElement
      : container instanceof HTMLElement
        ? container
        : null;
  svgHtml.value = prepareSvg(svg);
  open.value = true;
  document.body.style.overflow = "hidden";
  await nextTick();
  const dialog = dialogRef.value;
  if (dialog && !dialog.open) {
    dialog.showModal();
  }
  dialog?.focus();
}

function close() {
  if (!open.value) return;
  const dialog = dialogRef.value;
  if (dialog?.open) {
    dialog.close();
  }
  open.value = false;
  svgHtml.value = "";
  document.body.style.overflow = "";
  const target = previousFocus;
  previousFocus = null;
  if (target?.isConnected) {
    target.focus();
  }
}

function onDocumentClick(event: MouseEvent) {
  if (open.value) return;
  const target = event.target as Element | null;
  const container = target?.closest(".vp-doc .mermaid");
  if (!container) return;
  void openFromContainer(container);
}

function onKeydown(event: KeyboardEvent) {
  if (open.value) {
    if (event.key === "Escape") {
      event.preventDefault();
      close();
    }
    return;
  }
  if (event.key !== "Enter" && event.key !== " ") return;
  const target = event.target as Element | null;
  const container = target?.closest(".vp-doc .mermaid");
  if (!container) return;
  event.preventDefault();
  void openFromContainer(container);
}

watch(
  () => route.path,
  async () => {
    await nextTick();
    enhanceDiagrams();
  },
);

onMounted(() => {
  enhanceDiagrams();
  observer = new MutationObserver(() => enhanceDiagrams());
  observer.observe(document.body, { childList: true, subtree: true });
  document.addEventListener("click", onDocumentClick);
  document.addEventListener("keydown", onKeydown);
});

onUnmounted(() => {
  observer?.disconnect();
  observer = null;
  document.removeEventListener("click", onDocumentClick);
  document.removeEventListener("keydown", onKeydown);
  if (dialogRef.value?.open) {
    dialogRef.value.close();
  }
  document.body.style.overflow = "";
});
</script>

<template>
  <Teleport to="body">
    <dialog
      v-if="open"
      ref="dialogRef"
      tabindex="-1"
      class="mermaid-lightbox-dialog"
      aria-label="架构图预览"
      @click="close"
      @cancel.prevent="close"
    >
      <div class="mermaid-lightbox-stage" v-html="svgHtml" />
    </dialog>
  </Teleport>
</template>

<style scoped>
.mermaid-lightbox-dialog {
  margin: auto;
  padding: 0;
  border: 1px solid var(--vp-c-divider);
  border-radius: 12px;
  background: var(--vp-c-bg);
  box-shadow: 0 24px 64px rgba(0, 0, 0, 0.35);
  width: min(94vw, 1440px);
  height: 88vh;
  max-width: none;
  max-height: none;
  overflow: hidden;
  outline: none;
}

.mermaid-lightbox-dialog::backdrop {
  background: rgba(15, 23, 42, 0.72);
  backdrop-filter: blur(4px);
}

.mermaid-lightbox-stage {
  width: 100%;
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  overflow: auto;
  cursor: zoom-out;
}

.mermaid-lightbox-stage :deep(svg) {
  width: 100%;
  height: 100%;
  object-fit: contain;
}
</style>
