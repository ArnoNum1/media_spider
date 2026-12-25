# 淘宝商品页评论采集
# 平台自动处理：参数传递、数据入库（「执行记录」中查看日志/导出Excel）
# 脚本使用框架类开发，IDE 可识别方法（无红色波浪线）
#
# 采集流程：
#   1. 逐个打开商品页网址
#   2. 滚动找「查看全部评价」→ 点击 → 滚动采集评论
#   3. 关闭评论弹窗 → 下一个商品
#
# Excel Sheet「评论」：用户名称 / 时间 / 购买款式 / 点赞数 / 评论内容

# === 参数（input() 形式：第一个参数是前端显示的提示语，第二个是默认值）===
# 用户在前端修改的参数值会通过 input() 真正生效
urls = input("商品页网址（逗号或换行分隔）", "")

# === Excel 列定义（Sheet「评论」的表头）===
COLUMNS = ["用户名称", "时间", "购买款式", "点赞数", "评论内容"]

# === 采集流程 ===
from spider import SpiderFramework

spider = SpiderFramework()

# 全局时延：每个操作前随机等待（模拟人类节奏，过快的连续操作会触发风控）
spider.set_delay(2, 4)

# 分批长冷却：每滚动 20 次（约 400 条评论）长休眠 60~120 秒。
# 平台限流按"单会话累计请求量"判定，实测即使 10 秒/轮，连续 30 分钟
# 仍会被拒并返回空列表（表现为"爬不彻底"）。必须定期静默让限流窗口清零。
spider.set_scroll_cooldown(20, (60, 120))

# 初始化 Sheet
spider.excel_switch_sheet("评论", COLUMNS)

# 解析网址列表（兼容逗号、换行、空格分隔）
url_list = [u.strip() for u in urls.replace("\n", ",").split(",") if u.strip()]
spider._log(f"[采集] 共 {len(url_list)} 个商品页网址")

total = len(url_list)

# ========== 逐个商品采集 ==========
for idx, url in enumerate(url_list, 1):
    spider._log(f"[采集] === 商品 {idx}/{total} ===")

    # 单商品失败不中断整轮：每个商品独立 try/except
    try:
        # ===== 1. 打开商品页 =====
        spider.goto(url)
        spider.wait(3)

        # 评论弹窗关闭按钮
        review_close_btn = "/html/body/div[5]/div[2]/div[1]/img"

        # ===== 2. 向下滚动找「查看全部评价」按钮（滚一次找一次，出现即点） =====
        for _ in range(8):  # 最多滚 8 次，防止死循环
            if spider.exists_text("查看全部评价"):
                break
            spider.scroll(500)
            spider.wait(1)
        spider.wait(2)

        # ===== 3. 点击「查看全部评价」 =====
        if not spider.exists_text("查看全部评价"):
            spider._log("[采集] 滚动后仍未找到『查看全部评价』按钮，跳过评论采集")
        else:
            spider.click_text("查看全部评价")
            spider.wait(3)

            # ===== 4. 滚动采集评论 =====
            # 策略：滚动几次 → 采集当前 DOM 全部评论 → 去重后若新增为 0 则计数，
            #       连续 N 次无新增则判定到底。
            # 关键修复：评论列表在独立容器（comments--ChxC7GEN，overflow-y: scroll），
            #   window 滚动可能不触发评论懒加载 → 用 scroll_container 滚动评论容器。
            max_no_change = 8  # 连续8次滚动无新评论则判定到底（提高到 8 给懒加载更多触发机会）

            # 去重 key：用户名+时间+内容 三元组
            seen_comments = set()
            no_change_count = 0
            # 限流确认：首次判定"到底"前先冷却再试一次，避免把限流返回的空列表
            # 误判成评论到底（这是"爬不彻底"的主因）
            end_confirmed = False
            comment_xpath = "//div[contains(@class,'Comment--')]"
            comment_fields = {
                "用户名称": ".//div[contains(@class,'userName')]//span",
                "时间": ".//div[contains(@class,'meta')]",
                "评论内容": ".//div[contains(@class,'content')]",
                "点赞数": ".//div[contains(@class,'headerBtnsWrap')]/div[2]/div",
            }

            # 评论容器选择器（class 含 "comments--"，框架会自动挑可滚动的那个）
            # 注意：滚动必须走 spider.scroll_container()，框架内置随机间隔
            #       （两次滚动强制 2~5 秒），直接 execute_script 高频滚动会被平台禁用
            comment_container = '[class*="comments--"]'

            while True:
                # 每轮先检查是否被风控拦截（滑块/访问被拒绝）。
                # 命中后继续滚动只会加重风控等级，必须立即停止。
                if spider.detect_block():
                    spider._log("[风控] 检测到访问被拒绝/验证拦截，停止本商品采集")
                    # 被限流后必须拉长静默期（指数退避），否则下个商品会继续被拒
                    spider.raise_cooldown()
                    break

                # 批量提取当前所有可见评论（JS DOM 读取，无网络请求，无风控风险）
                comments = spider.extract_table(comment_xpath, comment_fields)

                new_count = 0
                for c in comments:
                    content = c.get("评论内容", "")
                    user = c.get("用户名称", "")
                    if not content:
                        continue
                    # 三元组去重
                    meta_raw = c.get("时间", "")
                    dedup_key = (user, meta_raw, content)
                    if dedup_key in seen_comments:
                        continue
                    seen_comments.add(dedup_key)

                    # 拆分 meta → 时间 + 购买款式
                    # 格式："2026年8月25日已购：扫拖5水箱款"
                    meta = meta_raw
                    if "已购" in meta:
                        parts = meta.split("已购")
                        date = parts[0].strip()
                        sku = "已购" + parts[1].strip()
                    else:
                        date = meta
                        sku = ""

                    spider.push_value(user, column="用户名称")
                    spider.push_value(date, column="时间")
                    spider.push_value(sku, column="购买款式")
                    spider.push_value(c.get("点赞数", "0"), column="点赞数")
                    spider.push_value(content, column="评论内容")
                    spider.excel_newline()
                    new_count += 1

                # 滚动评论容器到底部（触发懒加载）
                # scroll_container 内部已含防风控随机间隔（2~5 秒）+ 滚动后随机停顿，
                # 不再额外 wait(3)，避免双重等待拖慢采集
                spider.scroll_container(comment_container, 'bottom')

                # 底部判断：连续多次滚动无新评论
                if new_count == 0:
                    no_change_count += 1
                    if no_change_count >= max_no_change:
                        # 首次判定到底：先确认不是被限流（限流时接口返回空列表，
                        # 与"真的到底"表现完全一样）。冷却后重试一轮：
                        # 若恢复出数据 → 是限流，继续采集；仍无数据 → 真到底。
                        if not end_confirmed:
                            end_confirmed = True
                            spider._log(
                                f"[采集] 连续{max_no_change}次无新评论，"
                                f"先冷却确认是否被限流（非真到底）"
                            )
                            spider.cooldown(reason="到底确认前冷却")
                            if spider.detect_block():
                                spider._log("[风控] 页面已出现拦截提示，停止本商品采集")
                                break
                            no_change_count = 0
                            continue
                        spider._log(f"[采集] 冷却后仍无新评论，确认评论已到底部")
                        break
                    # 无新增时多等一会（AJAX 可能还在返回），再继续下一轮滚动
                    spider.wait(2)
                else:
                    end_confirmed = False
                    no_change_count = 0
                    # 有数据返回说明未被限流，复位退避等级
                    spider.reset_cooldown_backoff()
                    spider._log(f"[采集] 新增 {new_count} 条评论，累计 {len(seen_comments)} 条")

            spider._log(f"[采集] 评论采集完成，共 {len(seen_comments)} 条")

        # ===== 5. 关闭评论弹窗 =====
        if spider.exists(review_close_btn):
            spider.click(review_close_btn)
            spider.wait(2)

    except Exception as e:
        # 单商品失败：记录日志，继续下一个商品
        spider._log(f"[采集] 商品 {idx} 采集失败: {str(e)}，跳过该商品")

# ========== 6. 采集完成 ==========
review_rows = len(spider.get_data())
spider._log(f"[采集] 全部完成：共采集评论 {review_rows} 条")

spider.close()
