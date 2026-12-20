/**
 * 底部固定文案（任务书第 8 节原文，不得改写）。
 * 排版改为两栏，压缩固定占位高度。
 */
export default function DisclosureFooter() {
  return (
    <footer className="disclosure">
      <p>
        <strong>隐私说明：</strong>
        对话记录只保存在你的浏览器本地，可随时一键清除；服务端不存储你的任何内容。你的问题会发送给你自行配置的模型服务商处理，适用其隐私政策。
      </p>
      <p>
        <strong>免责声明：</strong>
        本系统输出仅供学习与研究，不构成法律意见；涉及具体纠纷请咨询执业律师。
      </p>
    </footer>
  );
}
