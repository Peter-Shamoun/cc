export function trackInputModality(root: HTMLElement = document.documentElement): () => void {
  const key = (e: KeyboardEvent) => {
    if (e.key === 'Tab' || (e.key === 'Escape' && e.shiftKey) || e.key === 'F6') root.setAttribute('data-kbd', '');
  };
  const pointer = () => root.removeAttribute('data-kbd');
  window.addEventListener('keydown', key, true);
  window.addEventListener('pointerdown', pointer, true);
  return () => {
    window.removeEventListener('keydown', key, true);
    window.removeEventListener('pointerdown', pointer, true);
    root.removeAttribute('data-kbd');
  };
}
