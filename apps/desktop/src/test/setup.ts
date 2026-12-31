import '@testing-library/jest-dom/vitest';

// jsdom has no layout, so it does not implement scrolling; the chat scrolls on update.
if (typeof Element !== 'undefined' && typeof Element.prototype.scrollTo !== 'function') {
  Element.prototype.scrollTo = () => undefined;
}
