<script setup lang="ts">
import { onMounted, onUnmounted, ref } from "vue";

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

function close() {
  open.value = false;
  dragging.value = false;
  svgHtml.value = "";
  document.body.style.overflow = "";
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

function onDocumentClick(event: MouseEvent) {
  if (open.value) return;
  const target = event.target as Element | null;
  const container = target?.closest(".vp-doc .mermaid");
  if (!container) return;
  const svg = container.querySelector("svg");
  if (!svg) return;
  svgHtml.value = prepareSvg(svg);
  resetView();
  open.value = true;
  document.body.style.overflow = "hidden";
}

function onKeydown(event: KeyboardEvent) {
  if (!open.value) return;
  if (event.key === "Escape") {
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

onMounted(() => {
  document.addEventListener("click", onDocumentClick);
  document.addEventListener("keydown", onKeydown);
});

onUnmounted(() => {
  document.removeEventListener("click", onDocumentClick);
  document.removeEventListener("keydown", onKeydown);
  document.body.style.overflow = "";
});
</script>

<template>
  <Teleport to="body">
    <div
      v-if="open"
      class="mermaid-lightbox-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="架构图全屏预览"
      @click.self="close"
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
    </div>
  </Teleport>
</template>

<style scoped>
.mermaid-lightbox-backdrop {
  position: fixed;
  inset: 0;
  z-index: 200;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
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

.mermaid-lightbox-btn:hover {
  border-color: var(--vp-c-brand-1);
  color: var(--vp-c-brand-1);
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
