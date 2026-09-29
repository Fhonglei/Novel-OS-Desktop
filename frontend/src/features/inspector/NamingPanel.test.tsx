/**
 * 命名一致性面板。
 *
 * 钉住两件事：空库不能显示成「没问题」；每条问题能点进涉及的设定，
 * 而没有分类页的类型（物品、术语）不给一个跳不过去的按钮。
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { NamingPanel } from '@/features/inspector/StatusPanels';
import { fetchNamingConsistency } from '@/services/inspectorClient';
import type { NamingConsistencyReport } from '@/types/inspector';

vi.mock('@/services/inspectorClient', () => ({
  fetchNamingConsistency: vi.fn(),
}));

const fetchMock = vi.mocked(fetchNamingConsistency);

const SCOPE = '只比对设定库里已确认设定的正名、别名与其他写法，不检查正文里的写法；待确认的设定不参与。';

function report(overrides: Partial<NamingConsistencyReport> = {}): NamingConsistencyReport {
  return {
    project_id: 'p1', is_model_generated: false, checked_asset_count: 0,
    checked_by_type: [], skipped_candidate_count: 0, issues: [], scope_note: SCOPE,
    message: '设定库里还没有已确认的角色、地点、势力、物品或术语，没有可比对的名字，所以这不代表命名没有问题。',
    ...overrides,
  };
}

beforeEach(() => {
  fetchMock.mockReset();
});

describe('NamingPanel', () => {
  it('没有项目时提示先选项目，不发请求', () => {
    render(<NamingPanel projectId="" />);
    expect(screen.getByText('请先在顶栏选择项目。')).toBeTruthy();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('空库说清是「没有可比对的名字」，不显示成通过', async () => {
    fetchMock.mockResolvedValue(report());
    render(<NamingPanel projectId="p1" />);
    await waitFor(() => expect(screen.getByText(/不代表命名没有问题/)).toBeTruthy());
    expect(screen.queryByText(/未发现/)).toBeNull();
    expect(screen.queryByText(/参与检查/)).toBeNull();
    // 检查范围必须写出来：用户要知道正文没被查。
    expect(screen.getByText(SCOPE)).toBeTruthy();
  });

  it('比对过没问题时给出检查了多少个', async () => {
    fetchMock.mockResolvedValue(report({
      checked_asset_count: 3,
      checked_by_type: [
        { asset_type: 'character', asset_type_label: '角色', count: 2 },
        { asset_type: 'location', asset_type_label: '地点', count: 1 },
        { asset_type: 'item', asset_type_label: '物品与道具', count: 0 },
      ],
      skipped_candidate_count: 1,
      message: '检查了 3 个已确认的命名实体，未发现重名、同人异名或别名冲突。',
    }));
    render(<NamingPanel projectId="p1" />);
    await waitFor(() => expect(screen.getByText(/检查了 3 个/)).toBeTruthy());
    expect(screen.getByText('参与检查：角色 2 · 地点 1')).toBeTruthy();
    expect(screen.getByText('另有 1 条待确认的设定没有参与检查。')).toBeTruthy();
  });

  it('列出每条问题、建议，并能点进涉及的设定', async () => {
    const onOpenAsset = vi.fn();
    fetchMock.mockResolvedValue(report({
      checked_asset_count: 3,
      message: '检查了 3 个已确认的命名实体，发现 2 处命名冲突。建议到设定库里逐条处理。',
      issues: [
        {
          kind: 'alias_shadows_primary_name', kind_label: '同人异名',
          original: '黑焰公子', normalized: '林烬',
          reason: '「黑焰公子」既是角色「林烬」登记的别名，又被单独登记为另一个角色的正名，构成同人异名。',
          suggestion: '如果确实是两个不同的角色：编辑「林烬」，从别名里去掉「黑焰公子」。',
          assets: [
            { asset_id: 'a1', asset_type: 'character', asset_type_label: '角色', name: '林烬', status: 'canon' },
            { asset_id: 'a2', asset_type: 'character', asset_type_label: '角色', name: '黑焰公子', status: 'canon' },
          ],
        },
        {
          kind: 'duplicate_primary_name', kind_label: '重名',
          original: '灵石', normalized: '灵石', reason: '物品与道具里有 2 个资产共用同一正名「灵石」。',
          suggestion: '逐条打开核对。',
          assets: [
            { asset_id: 'i1', asset_type: 'item', asset_type_label: '物品与道具', name: '灵石', status: 'canon' },
            { asset_id: 'i2', asset_type: 'item', asset_type_label: '物品与道具', name: '灵石', status: 'plan' },
          ],
        },
      ],
    }));
    render(<NamingPanel projectId="p1" onOpenAsset={onOpenAsset} />);

    await waitFor(() => expect(screen.getByText('2 处冲突')).toBeTruthy());
    expect(screen.getByText('「黑焰公子」→「林烬」')).toBeTruthy();
    expect(screen.getByText('同人异名')).toBeTruthy();
    expect(screen.getByText(/建议：如果确实是两个不同的角色/)).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: '角色「黑焰公子」' }));
    expect(onOpenAsset).toHaveBeenCalledWith(expect.objectContaining({ asset_id: 'a2' }));

    // 物品没有分类页：只列名字，不给跳不过去的按钮。
    expect(screen.getByText('「灵石」')).toBeTruthy();
    expect(screen.queryByRole('button', { name: /物品与道具/ })).toBeNull();
    expect(screen.getAllByText('物品与道具「灵石」')).toHaveLength(2);
  });

  it('读取失败时显示错误并可重试', async () => {
    fetchMock.mockRejectedValueOnce(new Error('网络断了'));
    render(<NamingPanel projectId="p1" />);
    await waitFor(() => expect(screen.getByRole('alert')).toBeTruthy());
    fetchMock.mockResolvedValue(report());
    fireEvent.click(screen.getByRole('button', { name: '重试' }));
    await waitFor(() => expect(screen.getByText(/不代表命名没有问题/)).toBeTruthy());
  });
});
