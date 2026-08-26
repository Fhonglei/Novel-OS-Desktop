import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

function Fixture() {
  return <button type="button">测试基座可用</button>;
}

describe('前端测试基座', () => {
  it('在 jsdom 中渲染 React 组件', () => {
    render(<Fixture />);
    expect(screen.getByRole('button', { name: '测试基座可用' })).toBeTruthy();
  });
});
