<script setup lang="ts">
import { nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import { useRoute } from "vitepress";

const route = useRoute();
const dialogRef = ref<HTMLDialogElement | null>(null);
const closeBtnRef = ref<HTMLButtonElement | null>(null);

const open = ref(false);
const svgHtml = ref("");
const scale = ref(1);
const offsetX = ref(0);
const offsetY = ref(0);
const dragging = ref(false);

let dragStartX = 0;
let dragStartY = 0;
let originX = 0;
let originY = 0;
let previousFocus: HTMLElement | null = null;
let observer: MutationObserver | null = null;

const MIN_SCALE = 0.5;
const MAX_SCALE = 4;

function clampScale(value: number): number {
  return Math.min(MAX_SCALE, Math.max(MIN_SCALE, Math.round(value * 100) / 100));
}

function resetView() {
  scale.value = 1;
  offsetX.value = 0;
  offsetY.value = 0;
}

function zoom(delta: number) {
  scale.value = clampScale(scale.value + delta);
}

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
  resetView();
  open.value = true;
  document.body.style.overflow = "hidden";
  await nextTick();
  const dialog = dialogRef.value;
  if (dialog && !dialog.open) {
    dialog.showModal();
  }
  closeBtnRef.value?.focus();
}

function close() {
  if (!open.value) return;
  const dialog = dialogRef.value;
  if (dialog?.open) {
    dialog.close();
  }
  open.value = false;
  dragging.value = false;
  svgHtml.value = "";
  document.body.style.overflow = "";
  const target = previousFocus;
  previousFocus = null;
  if (target?.isConnected) {
    target.focus();
  }
}

function onDialogClick(event: MouseEvent) {
  if (event.target === dialogRef.value) {
    close();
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
  if (!open.value) {
    if (event.key !== "Enter" && event.key !== " ") return;
    const target = event.target as Element | null;
    const container = target?.closest(".vp-doc .mermaid");
    if (!container) return;
    event.preventDefault();
    void openFromContainer(container);
    return;
  }
  if (event.key === "Escape") {
    event.preventDefault();
    close();
  } else if (event.key === "+" || event.key === "=") {
    zoom(0.25);
  } else if (event.key === "-") {
    zoom(-0.25);
  } else if (event.key === "0") {
    resetView();
  }
}

function onWheel(event: WheelEvent) {
  event.preventDefault();
  zoom(event.deltaY < 0 ? 0.15 : -0.15);
}

function onPointerDown(event: PointerEvent) {
  if (event.button !== 0) return;
  dragging.value = true;
  dragStartX = event.clientX;
  dragStartY = event.clientY;
  originX = offsetX.value;
  originY = offsetY.value;
  (event.currentTarget as HTMLElement).setPointerCapture(event.pointerId);
}

function onPointerMove(event: PointerEvent) {
  if (!dragging.value) return;
  offsetX.value = originX + (event.clientX - dragStartX);
  offsetY.value = originY + (event.clientY - dragStartY);
}

function onPointerUp(event: PointerEvent) {
  if (!dragging.value) return;
  dragging.value = false;
  (event.currentTarget as HTMLElement).releasePointerCapture(event.pointerId);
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
      class="mermaid-lightbox-dialog"
      aria-label="架构图全屏预览"
      @click="onDialogClick"
      @cancel.prevent="close"
    >
      <div class="mermaid-lightbox-panel">
        <div class="mermaid-lightbox-toolbar">
          <span class="mermaid-lightbox-hint">滚轮缩放 · 拖拽平移 · Esc 关闭</span>
          <div class="mermaid-lightbox-actions">
            <button type="button" class="mermaid-lightbox-btn" @click="zoom(-0.25)">
              −
            </button>
            <span class="mermaid-lightbox-zoom">{{ Math.round(scale * 100) }}%</span>
            <button type="button" class="mermaid-lightbox-btn" @click="zoom(0.25)">
              +
            </button>
            <button type="button" class="mermaid-lightbox-btn" @click="resetView">
              重置
            </button>
            <button
              ref="closeBtnRef"
              type="button"
              class="mermaid-lightbox-btn mermaid-lightbox-close"
              @click="close"
            >
              关闭
            </button>
          </div>
        </div>
        <div
          class="mermaid-lightbox-stage"
          :class="{ 'is-dragging': dragging }"
          @wheel="onWheel"
          @pointerdown="onPointerDown"
          @pointermove="onPointerMove"
          @pointerup="onPointerUp"
          @pointercancel="onPointerUp"
        >
          <div
            class="mermaid-lightbox-canvas"
            :style="{
              transform: `translate(${offsetX}px, ${offsetY}px) scale(${scale})`,
            }"
            v-html="svgHtml"
          />
        </div>
      </div>
    </dialog>
  </Teleport>
</template>

<style scoped>
.mermaid-lightbox-dialog {
  margin: auto;
  padding: 0;
  border: none;
  background: transparent;
  max-width: none;
  max-height: none;
  overflow: visible;
}

.mermaid-lightbox-dialog::backdrop {
  background: rgba(15, 23, 42, 0.72);
  backdrop-filter: blur(4px);
}

.mermaid-lightbox-panel {
  display: flex;
  flex-direction: column;
  width: min(94vw, 1440px);
  height: 88vh;
  border: 1px solid var(--vp-c-divider);
  border-radius: 12px;
  background: var(--vp-c-bg);
  box-shadow: 0 24px 64px rgba(0, 0, 0, 0.35);
  overflow: hidden;
}

.mermaid-lightbox-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 16px;
  border-bottom: 1px solid var(--vp-c-divider);
  background: var(--vp-c-bg-soft);
  flex-shrink: 0;
}

.mermaid-lightbox-hint {
  font-size: 13px;
  color: var(--vp-c-text-2);
}

.mermaid-lightbox-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.mermaid-lightbox-zoom {
  min-width: 48px;
  text-align: center;
  font-size: 13px;
  font-variant-numeric: tabular-nums;
  color: var(--vp-c-text-1);
}

.mermaid-lightbox-btn {
  padding: 4px 10px;
  border: 1px solid var(--vp-c-divider);
  border-radius: 6px;
  background: var(--vp-c-bg);
  color: var(--vp-c-text-1);
  font-size: 13px;
  line-height: 1.4;
  cursor: pointer;
}

.mermaid-lightbox-btn:hover,
.mermaid-lightbox-btn:focus-visible {
  border-color: var(--vp-c-brand-1);
  color: var(--vp-c-brand-1);
  outline: 2px solid var(--vp-c-brand-1);
  outline-offset: 1px;
}

.mermaid-lightbox-close {
  margin-left: 4px;
}

.mermaid-lightbox-stage {
  position: relative;
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  overflow: hidden;
  cursor: grab;
  user-select: none;
  touch-action: none;
  padding: 24px;
}

.mermaid-lightbox-stage.is-dragging {
  cursor: grabbing;
}

.mermaid-lightbox-canvas {
  width: 100%;
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  transform-origin: center center;
}

.mermaid-lightbox-canvas :deep(svg) {
  width: 100%;
  height: 100%;
  object-fit: contain;
}
</style>
