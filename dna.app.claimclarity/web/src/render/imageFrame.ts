const IMAGE_MAX_WIDTH = 768;
const IMAGE_MAX_HEIGHT = 480;

export function imageDisplayBox(width: number, height: number): { width: number; height: number } {
  const w = Number.isFinite(width) && width > 0 ? width : IMAGE_MAX_WIDTH;
  const h = Number.isFinite(height) && height > 0 ? height : IMAGE_MAX_HEIGHT;
  const scale = Math.min(1, IMAGE_MAX_WIDTH / w, IMAGE_MAX_HEIGHT / h);
  return {
    width: Math.max(1, Math.round(w * scale)),
    height: Math.max(1, Math.round(h * scale)),
  };
}
