# 小红书笔记评论采集
# 平台自动处理：参数传递、数据入库（「执行记录」中查看日志/导出Excel）
# 脚本使用框架类开发，IDE 可识别方法（无红色波浪线）
#
# 采集流程：
#   1. 逐个打开笔记页网址
#   2. 滚动加载全部主评论
#   3. 按「主评论」分组：先写主评论行，再展开其回复、逐条写回复行
#   4. 回复行在「所属主评论」列填该回复所属的主评论内容，主评论行该列为空
#
# Excel Sheet「评论」：用户名称 / 时间 / 地区 / 类型(主评论|回复评论) / 评论内容 / 所属主评论

# === 参数（input() 形式：第一个参数是前端显示的提示语，第二个是默认值）===
urls = input("笔记页网址（逗号或换行分隔）", "")

# === Excel 列定义 ===
REVIEW_COLUMNS = ["用户名称", "时间", "地区", "类型", "评论内容", "所属主评论"]

# === 采集流程 ===
from spider import SpiderFramework

spider = SpiderFramework()

# 全局时延：每个操作前随机等待（模拟人类节奏，过快的连续操作会触发风控）
spider.set_delay(2, 4)

# 分批长冷却：每滚动 20 次长休眠 60~120 秒。
# 平台限流按"单会话累计请求量"判定，持续滚动会被拒并返回空数据
# （表现为"爬不彻底"）。定期静默让限流窗口清零。
spider.set_scroll_cooldown(20, (60, 120))

# 初始化 Sheet
spider.excel_switch_sheet("评论", REVIEW_COLUMNS)

# 解析网址列表（兼容逗号、换行、空格分隔）
url_list = [u.strip() for u in urls.replace("\n", ",").split(",") if u.strip()]
spider._log(f"[采集] 共 {len(url_list)} 个笔记页网址")

total = len(url_list)


# ========== 评论采集内部逻辑 ==========
def collect_comments():
    """在笔记详情页采集评论（主评论 + 回复，合并到同一 Sheet）

    结构：
      div.parent-comment
        div.comment-item            ← 主评论
          div.reply-container
            div.comment-item-sub    ← 回复
        展开按钮：div.show-more（"展开 N 条回复"）

    格式：主评论行「所属主评论」为空；回复行「所属主评论」填所属主评论内容。
    """
    parent_xpath = "//div[contains(@class,'parent-comment')]"
    main_fields = {
        "用户名称": ".//div[contains(@class,'author')]/a[contains(@class,'name')]",
        "时间": ".//div[contains(@class,'date')]/span[1]",
        "地区": ".//span[contains(@class,'location')]",
        "评论内容": ".//div[contains(@class,'content')]//span[contains(@class,'note-text')]",
    }
    reply_fields = {
        "用户名称": ".//div[contains(@class,'author')]/a[contains(@class,'name')]",
        "时间": ".//div[contains(@class,'date')]/span[1]",
        "评论内容": ".//div[contains(@class,'content')]//span[contains(@class,'note-text')]",
    }

    # 已处理的主评论内容（滚动加载去重）
    seen_main = set()
    # 已处理的回复 key（主评论内容+回复者+回复内容，跨主评论重名不误删）
    seen_reply = set()

    def write_main(user, time, region, content):
        """写主评论行（所属主评论为空）"""
        spider.push_value(user, column="用户名称")
        spider.push_value(time, column="时间")
        spider.push_value(region, column="地区")
        spider.push_value("主评论", column="类型")
        spider.push_value(content, column="评论内容")
        spider.push_value("", column="所属主评论")
        spider.excel_newline()

    def write_reply(user, time, content, main_content):
        """写回复行（所属主评论填主评论内容）"""
        spider.push_value(user, column="用户名称")
        spider.push_value(time, column="时间")
        spider.push_value("", column="地区")
        spider.push_value("回复评论", column="类型")
        spider.push_value(content, column="评论内容")
        spider.push_value(main_content, column="所属主评论")
        spider.excel_newline()

    # ===== 阶段 A：滚动加载全部主评论并写入 =====
    # 关键：主评论是滚动懒加载的（每页约 10 条，共可上百条）。
    # 必须滚到页面最底部才能触发下一页加载；固定像素滚动（如 scroll(1200)）
    # 在展开长回复后会停在回复中间，无法触达底部 → 漏采后续主评论。
    # 判底：唯一判定标准是页面底部出现「- THE END -」（end-container），
    # 出现即代表全部评论已加载完，立即结束。
    main_total = 0
    processed_parents = 0  # 已处理到第几个 parent（增量遍历，避免每轮重复提取）
    scroll_round = 0
    max_scroll_rounds = 200  # 安全上限：限流时 THE END 永不出现，防止死循环

    while True:
        scroll_round += 1
        if scroll_round > max_scroll_rounds:
            spider._log(
                f"[采集] 滚动轮数达上限 {max_scroll_rounds}，停止主评论加载"
                f"（共 {main_total} 条，可能被限流）"
            )
            break

        # 每轮先检查是否被风控拦截（滑块/访问被拒绝）。
        # 命中后继续滚动只会加重风控等级，必须立即停止。
        if spider.detect_block():
            spider._log("[风控] 检测到访问被拒绝/验证拦截，停止本笔记采集")
            spider.raise_cooldown()
            break

        # 当前可见的主评论数
        parent_count = len(spider.extract_list(parent_xpath))
        new_count = 0

        # 只处理"新增"的主评论：从 processed_parents+1 开始（懒加载追加到末尾，顺序稳定）
        for i in range(processed_parents + 1, parent_count + 1):
            main_comment_xpath = (
                f"({parent_xpath})[{i}]/div[contains(@class,'comment-item')]"
            )
            mains = spider.extract_table(main_comment_xpath, main_fields)
            for m in mains:
                content = m.get("评论内容", "")
                user = m.get("用户名称", "")
                if not content:
                    continue
                dedup_key = (user, content)
                if dedup_key in seen_main:
                    continue
                seen_main.add(dedup_key)
                main_total += 1
                new_count += 1

                # 写主评论行（所属主评论为空）
                write_main(user, m.get("时间", ""), m.get("地区", ""), content)
                spider._log(f"[采集] 主评论[{main_total}] {user}: {content[:40]}")
        processed_parents = parent_count

        # 滚到页面底部触发下一页主评论加载
        spider.scroll('bottom')

        # 条件等待 THE END：滚动到底后，懒加载是异步的（网络请求+渲染需要时间）。
        # 轮询检查 end-container（THE END）是否出现——出现即全部加载完，立即结束。
        end_xpath = "//div[contains(@class,'end-container')]"
        max_wait_rounds = 30  # 每轮 2 秒，最多等 60 秒
        for _ in range(max_wait_rounds):
            spider.wait(2)
            if spider.exists(end_xpath):
                spider._log(f"[采集] 检测到 THE END 标记，主评论已全部加载完毕（共 {main_total} 条）")
                break
        else:
            # 超时未出现 THE END：说明还有新评论在加载，继续下一轮滚动处理
            # 若本轮完全无新增，可能是被限流（接口返回空）而非还在加载
            if new_count == 0:
                spider._log(
                    f"[采集] 本轮无新增且未出现 THE END，冷却确认是否被限流"
                )
                spider.cooldown(reason="无新增时冷却确认")
            else:
                spider.reset_cooldown_backoff()
            spider._log(f"[采集] 尚未出现 THE END，继续滚动加载（已加载 {main_total} 条主评论）")
            continue

        # THE END 已出现，结束
        break

    spider._log(f"[采集] 阶段A完成：加载并写入主评论 {main_total} 条")

    # ===== 阶段 B：统一采集每个主评论的回复 =====
    # 主评论已全部加载（DOM 中全部存在），此时逐个展开并采集回复，
    # 不再影响主评论加载（回复展开不会改变 parent-comment 的顺序）。
    parent_count = len(spider.extract_list(parent_xpath))
    for i in range(1, parent_count + 1):
        # 取该主评论内容（用于回复行的「所属主评论」列）
        main_comment_xpath = (
            f"({parent_xpath})[{i}]/div[contains(@class,'comment-item')]"
        )
        mains = spider.extract_table(main_comment_xpath, main_fields)
        if not mains:
            continue
        m = mains[0]
        content = m.get("评论内容", "")
        if not content:
            continue

        sub_xpath = (
            f"({parent_xpath})[{i}]//div[contains(@class,'comment-item-sub')]"
        )
        show_more = (
            f"({parent_xpath})[{i}]//div[contains(@class,'show-more')]"
        )

        # 展开回复 + 增量采集（点击展开/页面滚动后采集一次，
        # 避免漏采；无新增回复且无展开按钮才算采集完毕）
        expand_round = 0
        max_expand_rounds = 60  # 安全上限，防止死循环
        while True:
            # a) 采集当前可见回复（增量去重）
            subs = spider.extract_table(sub_xpath, reply_fields)
            batch_new = 0
            for s in subs:
                s_content = s.get("评论内容", "")
                s_user = s.get("用户名称", "")
                if not s_content:
                    continue
                r_key = (content, s_user, s_content)
                if r_key in seen_reply:
                    continue
                seen_reply.add(r_key)
                write_reply(s_user, s.get("时间", ""), s_content, content)
                batch_new += 1
            if batch_new:
                spider._log(
                    f"[采集] 主评论[{i}/{parent_count}] 回复新增 {batch_new} 条，"
                    f"累计 {len(seen_reply)} 条"
                )

            # b) 无展开按钮 → 采集完毕
            if not spider.exists(show_more):
                if batch_new == 0:
                    spider._log(
                        f"[采集] 主评论[{i}/{parent_count}] 回复采集完毕"
                    )
                break

            # c) 点击展开（展开后页面会滚动，点击方法自带 scrollIntoView）
            spider.click(show_more)
            spider.wait(2)
            expand_round += 1
            if expand_round >= max_expand_rounds:
                spider._log(
                    f"[采集] 主评论[{i}/{parent_count}] 展开轮数达上限 "
                    f"{max_expand_rounds}，停止"
                )
                break

    spider._log(f"[采集] 本笔记采集完成：主评论 {main_total} 条，回复 {len(seen_reply)} 条")


# ========== 逐个笔记采集 ==========
for idx, url in enumerate(url_list, 1):
    spider._log(f"[采集] === 笔记 {idx}/{total} ===")
    try:
        # ===== 1. 打开笔记页 =====
        spider.goto(url)
        spider.wait(3)

        # ===== 2. 采集评论 =====
        collect_comments()

    except Exception as e:
        # 单笔记失败：记录日志，继续下一个笔记
        spider._log(f"[采集] 笔记 {idx} 采集失败: {str(e)}，跳过该笔记")

# ========== 3. 采集完成 ==========
review_rows = len(spider.get_data())
spider._log(f"[采集] 全部完成：共采集 {review_rows} 条")
