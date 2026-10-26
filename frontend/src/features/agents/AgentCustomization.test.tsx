import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, expect, it, vi } from 'vitest';
import { AgentCustomization } from './AgentCustomization';
import { callSidecar } from '@/services/sidecarClient';

vi.mock('@/services/sidecarClient', () => ({ callSidecar: vi.fn() }));
const request = vi.mocked(callSidecar);
const library = { ['a'.repeat(32)]: { name: '核对原文', content: '核对原文出处。', keywords: ['资料'] } };
beforeEach(() => {
  request.mockReset();
  request.mockResolvedValue({ configuration: { instructions: '', skills: [] }, library });
});

it('保存长期指令和共享技能使用方式', async () => {
  const user = userEvent.setup();
  render(<AgentCustomization agentId="prose_writer" />);
  await user.type(await screen.findByLabelText('职责长期指令'), '保留人物动机');
  await user.selectOptions(screen.getByLabelText('核对原文使用方式'), 'always');
  await user.click(screen.getByRole('button', { name: '保存指令与技能' }));
  await waitFor(() => expect(request).toHaveBeenCalledWith('/api/agent-customizations/prose_writer', {
    method: 'PUT', body: JSON.stringify({ instructions: '保留人物动机', skills: [{ skill_id: 'a'.repeat(32), mode: 'always' }] }),
  }));
  expect((await screen.findByRole('status')).textContent).toContain('已保存');
});

it('保存失败保留输入，允许再次提交', async () => {
  const user = userEvent.setup();
  render(<AgentCustomization agentId="prose_writer" />);
  await user.type(await screen.findByLabelText('职责长期指令'), '保留原稿');
  request.mockRejectedValueOnce(new Error('保存失败'));
  await user.click(screen.getByRole('button', { name: '保存指令与技能' }));
  expect((await screen.findByRole('alert')).textContent).toContain('保存失败');
  expect((screen.getByLabelText('职责长期指令') as HTMLTextAreaElement).value).toBe('保留原稿');
});

it('恢复默认后保存清空指令和绑定', async () => {
  const user = userEvent.setup();
  render(<AgentCustomization agentId="prose_writer" />);
  await user.type(await screen.findByLabelText('职责长期指令'), '临时要求');
  await user.click(screen.getByRole('button', { name: '恢复默认（保存后生效）' }));
  await user.click(screen.getByRole('button', { name: '保存指令与技能' }));
  expect(request).toHaveBeenLastCalledWith('/api/agent-customizations/prose_writer', {
    method: 'PUT', body: JSON.stringify({ instructions: '', skills: [] }),
  });
});

it('修改共享技能保留绑定且不覆盖未保存的长期指令', async () => {
  const user = userEvent.setup();
  render(<AgentCustomization agentId="prose_writer" />);
  await user.type(await screen.findByLabelText('职责长期指令'), '未保存的要求');
  await user.click(screen.getByRole('button', { name: '编辑技能' }));
  await user.clear(screen.getByLabelText('技能内容'));
  await user.type(screen.getByLabelText('技能内容'), '核对新版原文。');
  request.mockResolvedValueOnce({ skill_id: 'a'.repeat(32), name: '核对原文', content: '核对新版原文。', keywords: ['资料'] });
  await user.click(screen.getByRole('button', { name: '保存共享技能' }));
  expect(request).toHaveBeenLastCalledWith(`/api/agent-customizations/skills/${'a'.repeat(32)}`, {
    method: 'PUT', body: JSON.stringify({ name: '核对原文', content: '核对新版原文。', keywords: ['资料'] }),
  });
  expect((screen.getByLabelText('职责长期指令') as HTMLTextAreaElement).value).toBe('未保存的要求');
  expect((await screen.findByRole('status')).textContent).toContain('共享技能已更新');
});
