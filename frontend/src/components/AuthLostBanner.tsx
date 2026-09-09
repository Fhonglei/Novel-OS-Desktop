import { useEffect, useState } from 'react';

import { onAuthLost, type AuthLostCode } from '@/services/sidecarClient';

/**
 * 启动令牌失效的全局横幅。
 *
 * 浏览器模式的高频场景：后端重启过（令牌每次启动都换）而标签页还开着，
 * 此后每个请求都被 403 拒绝。失败散落在各处的局部错误里，用户看到的是
 * 「到处都坏了」，其实一次刷新就能修好——刷新会重新请求 index.html，
 * 后端把本次启动的新令牌注进去（那张页面是 no-store 的，不会命中缓存）。
 *
 * 刷新前提醒复制未保存内容：令牌失效后自动保存同样全部失败，此刻编辑器里
 * 可能有一段只存在于内存里的文字，不提醒就刷新等于替用户丢字。
 *
 * 不提供「关闭」按钮：令牌失效后页面上没有任何操作能成功，
 * 允许收起横幅只会让用户面对一个处处失败又不说原因的界面。
 */
export function AuthLostBanner() {
  const [code, setCode] = useState<AuthLostCode | null>(null);

  // onAuthLost 返回取消订阅函数，恰好就是 effect 的清理函数。
  useEffect(() => onAuthLost(setCode), []);

  if (code === null) return null;

  return (
    <div className="auth-lost-bar" role="alert">
      <span>
        {code === 'invalid_launch_token'
          ? '后端服务重启过，这个页面还拿着上一次的连接令牌，所有操作都会被拒绝。'
            + '刷新本页即可重新连接——若正文里还有没保存住的文字，请先复制一份再刷新。'
          : '页面没有拿到连接令牌，通常是前端构建产物过期。'
            + '请重新运行 scripts\\serve-web.ps1 重建前端，再刷新本页。'}
      </span>
      <button type="button" onClick={() => window.location.reload()}>刷新页面</button>
    </div>
  );
}
