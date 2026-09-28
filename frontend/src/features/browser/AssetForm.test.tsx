/**
 * 设定录入表单测试。
 *
 * ## 这里守的四件事
 *
 * 1. **分层必须由用户选，且默认是待确认**（最高原则 11、12、13）。默认建成
 *    Canon 等于一路回车就写进了正式事实。
 * 2. **改 Canon 必须填原因**（规格 10.1）。没有原因的 Canon 变更几十章后无法
 *    回溯，等于没留痕。
 * 3. **编辑时 payload 整体替换，表单不管的键要原样带回**。漏了就等于静默删除
 *    `custom_fields`、`notes` 与 Agent 写的引用字段——不报错，几十章后才发现。
 * 4. **前端校验失败时不发请求**。让后端用 422 回答「退场早于出场」这种能在本地
 *    判出来的错，用户拿到的是一串 Pydantic 字段路径。
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { AssetForm } from '@/features/browser/AssetForm';
import { createAsset, updateAsset } from '@/services/inspectorClient';
import type { AssetView } from '@/types/inspector';

vi.mock('@/services/inspectorClient', () => ({
  createAsset: vi.fn(),
  updateAsset: vi.fn(),
}));

const mockedCreate = vi.mocked(createAsset);
const mockedUpdate = vi.mocked(updateAsset);

// vi.mock 工厂里建的 vi.fn() 不受 setup.ts 的 restoreAllMocks 影响，
// 调用记录会跨用例累积。
beforeEach(() => {
  mockedCreate.mockReset();
  mockedUpdate.mockReset();
});

function asset(overrides: Partial<AssetView> = {}): AssetView {
  return {
    asset_id: 'a-1',
    project_id: 'p-1',
    asset_type: 'character',
    name: '云无羁',
    summary: '被放逐的前任少主',
    payload: { identity: '前任少主' },
    status: 'canon',
    lifecycle: 'active',
    proposed_by_agent: null,
    proposed_in_run: null,
    canon_since_chapter: null,
    tags: [],
    created_at: null,
    updated_at: null,
    allowed_transitions: [],
    affects_generation: true,
    ...overrides,
  };
}

describe('新建', () => {
  it('默认建成待确认提案，不是 Canon', async () => {
    /*
     * 手工录入的设定多数确实该是 Canon，但把 Canon 设成默认意味着用户
     * 一路回车就写进了正式事实。写错一条 Canon 的代价远高于多点一次单选框。
     */
    mockedCreate.mockResolvedValue(asset({ status: 'candidate' }));
    render(<AssetForm
      projectId="p-1"
      assetType="character"
      label="角色"
      onSaved={vi.fn()}
      onCancel={vi.fn()}
    />);

    const candidate = screen.getByRole('radio', { name: /待确认提案/ }) as HTMLInputElement;
    const canon = screen.getByRole('radio', { name: /正式设定/ }) as HTMLInputElement;
    expect(candidate.checked).toBe(true);
    expect(canon.checked).toBe(false);

    await userEvent.type(screen.getByRole('textbox', { name: '名称' }), '云无羁');
    await userEvent.click(screen.getByRole('button', { name: '新建角色' }));

    await waitFor(() => expect(mockedCreate).toHaveBeenCalledTimes(1));
    expect(mockedCreate.mock.calls[0]![2]!.status).toBe('candidate');
  });

  it('两个分层各自写清后果，不是只给一个开关', () => {
    render(<AssetForm
      projectId="p-1"
      assetType="character"
      label="角色"
      onSaved={vi.fn()}
      onCancel={vi.fn()}
    />);
    // 「不参与生成」与「会注入上下文」是用户唯一能据以判断的信息。
    // getByRole 找不到就抛错，本身就是断言，不需要再 expect 一次存在性。
    screen.getByRole('radio', { name: /不参与生成/ });
    screen.getByRole('radio', { name: /会注入上下文/ });
  });

  it('选了正式设定就按 canon 提交', async () => {
    mockedCreate.mockResolvedValue(asset());
    render(<AssetForm
      projectId="p-1"
      assetType="character"
      label="角色"
      onSaved={vi.fn()}
      onCancel={vi.fn()}
    />);

    await userEvent.type(screen.getByRole('textbox', { name: '名称' }), '云无羁');
    await userEvent.click(screen.getByRole('radio', { name: /正式设定/ }));
    await userEvent.click(screen.getByRole('button', { name: '新建角色' }));

    await waitFor(() => expect(mockedCreate).toHaveBeenCalledTimes(1));
    expect(mockedCreate.mock.calls[0]![2]!.status).toBe('canon');
  });
});

describe('校验拦在本地', () => {
  it('名称空着时不发请求，并指出是名称那一栏', async () => {
    render(<AssetForm
      projectId="p-1"
      assetType="character"
      label="角色"
      onSaved={vi.fn()}
      onCancel={vi.fn()}
    />);

    await userEvent.click(screen.getByRole('button', { name: '新建角色' }));

    expect(mockedCreate).not.toHaveBeenCalled();
    expect(screen.getByRole('alert').textContent).toContain('名称必填');
  });

  it('退场早于出场时本地就拦下，不让后端用 422 回答', async () => {
    /*
     * 后端有同样的校验器，但它返回的是 422 加 Pydantic 字段路径——用户看到
     * 「保存失败」却不知道是哪一栏。能在本地判出来的就不该往上抛。
     */
    render(<AssetForm
      projectId="p-1"
      assetType="character"
      label="角色"
      onSaved={vi.fn()}
      onCancel={vi.fn()}
    />);

    await userEvent.type(screen.getByRole('textbox', { name: '名称' }), '云无羁');
    await userEvent.type(screen.getByRole('textbox', { name: '首次出场章节' }), '20');
    await userEvent.type(screen.getByRole('textbox', { name: '退场章节' }), '5');
    await userEvent.click(screen.getByRole('button', { name: '新建角色' }));

    expect(mockedCreate).not.toHaveBeenCalled();
    expect(screen.getByRole('alert').textContent).toContain('不能早于');
  });

  it('改过那一栏之后旧错误立刻消失', async () => {
    render(<AssetForm
      projectId="p-1"
      assetType="world_rule"
      label="世界规则"
      onSaved={vi.fn()}
      onCancel={vi.fn()}
    />);

    await userEvent.type(screen.getByRole('textbox', { name: '名称' }), '灵气浓度');
    await userEvent.click(screen.getByRole('button', { name: '新建世界规则' }));
    expect(screen.getByRole('alert').textContent).toContain('必填');

    // 留着旧提示会让用户以为改了也没用。
    await userEvent.type(screen.getByRole('textbox', { name: /规则描述/ }), '灵气随海拔递减');
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('红线选了非全书范围，约束对象那一栏才出现且必填', async () => {
    render(<AssetForm
      projectId="p-1"
      assetType="redline"
      label="红线"
      onSaved={vi.fn()}
      onCancel={vi.fn()}
    />);

    // 默认全书，不该有这一栏。
    expect(screen.queryByRole('textbox', { name: '约束对象' })).toBeNull();

    await userEvent.selectOptions(screen.getByRole('combobox', { name: '适用范围' }), 'volume');
    screen.getByRole('textbox', { name: '约束对象' });

    await userEvent.type(screen.getByRole('textbox', { name: '名称' }), '血脉保护');
    await userEvent.type(screen.getByRole('textbox', { name: /禁止内容/ }), '不得泄露主角血脉');
    await userEvent.click(screen.getByRole('button', { name: '新建红线' }));

    expect(mockedCreate).not.toHaveBeenCalled();
    expect(screen.getByRole('alert').textContent).toContain('必须指明约束对象');
  });
});

describe('编辑', () => {
  it('把已有 payload 读回表单，用户看到的是现值而不是空表单', () => {
    render(<AssetForm
      projectId="p-1"
      assetType="character"
      label="角色"
      editing={asset({ payload: { identity: '前任少主', power_level: '筑基后期' } })}
      onSaved={vi.fn()}
      onCancel={vi.fn()}
    />);

    expect((screen.getByRole('textbox', { name: '名称' }) as HTMLInputElement).value)
      .toBe('云无羁');
    expect((screen.getByRole('textbox', { name: '身份' }) as HTMLInputElement).value)
      .toBe('前任少主');
    expect((screen.getByRole('textbox', { name: '修为' }) as HTMLInputElement).value)
      .toBe('筑基后期');
  });

  it('改 Canon 不填原因就不发请求（规格 10.1）', async () => {
    render(<AssetForm
      projectId="p-1"
      assetType="character"
      label="角色"
      editing={asset({ status: 'canon' })}
      onSaved={vi.fn()}
      onCancel={vi.fn()}
    />);

    await userEvent.click(screen.getByRole('button', { name: '保存修改' }));

    // 没有原因的 Canon 变更几十章后无法回溯，等于没留痕。所以必须拦在本地。
    expect(mockedUpdate).not.toHaveBeenCalled();
    expect(screen.getByRole('alert').textContent).toContain('无法回溯');
  });

  it('填了原因就能保存，原因原样传给后端', async () => {
    mockedUpdate.mockResolvedValue(asset());
    render(<AssetForm
      projectId="p-1"
      assetType="character"
      label="角色"
      editing={asset({ status: 'canon' })}
      onSaved={vi.fn()}
      onCancel={vi.fn()}
    />);

    await userEvent.type(
      screen.getByRole('textbox', { name: '改动原因（必填）' }),
      '第 40 章他已经突破，修为要跟上',
    );
    await userEvent.click(screen.getByRole('button', { name: '保存修改' }));

    await waitFor(() => expect(mockedUpdate).toHaveBeenCalledTimes(1));
    expect(mockedUpdate.mock.calls[0]![2]!.reason).toBe('第 40 章他已经突破，修为要跟上');
  });

  it('表单不管的键原样带回——PUT 是整体替换，漏了就等于删', async () => {
    /*
     * 这是最危险的一种数据丢失：用户只改了一栏，却把 `custom_fields`、`notes`
     * 和 Agent 写的引用字段全清了。不报错，几十章后才发现「设定莫名其妙少了」。
     */
    mockedUpdate.mockResolvedValue(asset());
    render(<AssetForm
      projectId="p-1"
      assetType="character"
      label="角色"
      editing={asset({
        status: 'plan',
        payload: {
          identity: '前任少主',
          notes: '作者自己的备注',
          custom_fields: { 生辰: '冬月初七' },
          parent_asset_id: 'a-7f3c',
        },
      })}
      onSaved={vi.fn()}
      onCancel={vi.fn()}
    />);

    await userEvent.clear(screen.getByRole('textbox', { name: '身份' }));
    await userEvent.type(screen.getByRole('textbox', { name: '身份' }), '青岚宗少主');
    await userEvent.click(screen.getByRole('button', { name: '保存修改' }));

    await waitFor(() => expect(mockedUpdate).toHaveBeenCalledTimes(1));
    const sent = mockedUpdate.mock.calls[0]![2]!.payload!;
    expect(sent['identity']).toBe('青岚宗少主');
    expect(sent['notes']).toBe('作者自己的备注');
    expect(sent['custom_fields']).toEqual({ 生辰: '冬月初七' });
    expect(sent['parent_asset_id']).toBe('a-7f3c');
  });

  it('编辑时不给改分层，候选需到独立设定确认页处理', () => {
    render(<AssetForm
      projectId="p-1"
      assetType="character"
      label="角色"
      editing={asset({ status: 'candidate' })}
      onSaved={vi.fn()}
      onCancel={vi.fn()}
    />);

    // candidate → canon 是「确认提案」，有独立流程会记录确认人与原因。
    // 在编辑表单里顺手改掉分层等于绕过最高原则 11、12 的闸门。
    expect(screen.queryByRole('radio', { name: /正式设定/ })).toBeNull();
    expect(screen.getByText(/保存后可到待确认设定里选择正式或计划/)).toBeTruthy();
  });
});
