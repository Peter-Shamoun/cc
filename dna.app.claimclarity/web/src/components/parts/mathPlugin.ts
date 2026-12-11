import { createMathPlugin } from '@streamdown/math';
import 'katex/dist/katex.min.css';

export const mathPlugin = createMathPlugin({ singleDollarTextMath: true, errorColor: 'var(--danger)' });
