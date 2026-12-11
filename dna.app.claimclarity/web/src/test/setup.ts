import '@testing-library/jest-dom/vitest';
import { preloadMarkdown } from '../components/parts/Markdown';

await preloadMarkdown();

if (typeof Element !== 'undefined') {
  if (!Element.prototype.scrollTo) Element.prototype.scrollTo = function scrollTo() {} as Element['scrollTo'];
  if (!Element.prototype.scrollIntoView) Element.prototype.scrollIntoView = function scrollIntoView() {};
}
