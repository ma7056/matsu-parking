import datetime
import urllib.request
import json
from playwright.sync_api import sync_playwright

# =========================
# 你的 Firebase 設定
# =========================
PROJECT_ID = "matsu-parking-6ed22"
COLLECTION = "parking_records"
PARKING_URL = "https://parking.matsu.gov.tw/pay-temporary-parking"

tw_now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))
TODAY_KEY = tw_now.strftime("%Y-%m-%d")


# 1. 讀取 Firebase 今日待退車清單
def get_today_pending_cars():
    url = f"https://firestore.googleapis.com/v1/projects/{PROJECT_ID}/databases/(default)/documents/{COLLECTION}"
    req = urllib.request.Request(url)
    try:
        with urllib.request.urlopen(req) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        print(f"讀取 Firebase 失敗: {e}")
        return []

    pending = []
    for doc in data.get("documents", []):
        fields = doc.get("fields", {})
        date_val = fields.get("date", {}).get("stringValue", "")
        status_val = fields.get("status", {}).get("stringValue", "")
        if date_val == TODAY_KEY and status_val == "pending":
            doc_id = doc["name"].split("/")[-1]
            nickname = fields.get("nickname", {}).get("stringValue", "")
            plate = fields.get("plate", {}).get("stringValue", "")
            pending.append({"id": doc_id, "nickname": nickname, "plate": plate})
    return pending


# 2. 更新 Firebase 狀態與備註（含防覆蓋檢查！）
def update_car_status(doc_id, status, note=""):
    # 若要寫回 pending（警告訊息），先檢查是否已被球友手動標記為 done
    if status == "pending":
        check_url = f"https://firestore.googleapis.com/v1/projects/{PROJECT_ID}/databases/(default)/documents/{COLLECTION}/{doc_id}"
        try:
            with urllib.request.urlopen(urllib.request.Request(check_url)) as resp:
                current_data = json.loads(resp.read().decode("utf-8"))
                current_status = current_data.get("fields", {}).get("status", {}).get("stringValue", "")
                if current_status == "done":
                    print("  -> [防呆] 此車已被手動標記為「已完成退車」，不覆蓋狀態。")
                    return
        except Exception:
            pass

    url = (
        f"https://firestore.googleapis.com/v1/projects/{PROJECT_ID}/databases/(default)/documents/"
        f"{COLLECTION}/{doc_id}?updateMask.fieldPaths=status&updateMask.fieldPaths=note"
    )
    body = json.dumps({
        "fields": {
            "status": {"stringValue": status},
            "note": {"stringValue": note}
        }
    }).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="PATCH")
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req):
            print(f"  -> Firebase 已更新：status={status}, note={note}")
    except Exception as e:
        print(f"  -> 更新 Firebase 失敗: {e}")


# 3. 檢查是否有多台同尾號車輛
def has_multiple_cars(page):
    next_arrow = page.locator('button:has-text(">"), button[aria-label*="next" i]').first
    if next_arrow.count() > 0 and next_arrow.is_visible() and next_arrow.is_enabled():
        return True
    return False


# 4. 執行自動退車主流程
def main():
    print(f"[{tw_now.strftime('%Y-%m-%d %H:%M:%S')}] 開始執行自動退車，日期: {TODAY_KEY}")
    cars = get_today_pending_cars()
    if not cars:
        print("今日沒有待退車的車輛，結束執行。")
        return

    print(f"今日共有 {len(cars)} 台車待處理：{[c['plate'] for c in cars]}")
    manual_alert_list = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 412, "height": 915})
        page = context.new_page()

        for car in cars:
            plate = car["plate"]
            name = car["nickname"]
            print(f"\n處理中：{name} ({plate})")

            try:
                page.goto(PARKING_URL, timeout=30000)
                page.wait_for_load_state("networkidle")

                # 步驟 A：輸入車牌號碼並點擊「確認」
                page.locator('input[placeholder*="輸入車牌號碼"], input[type="text"]').first.fill(plate)
                page.get_by_role("button", name="確認").click()
                page.wait_for_timeout(2500)

                # 優先檢查是否出現「查無相關資訊」
                page_text_after_search = page.inner_text("body")
                if "查無相關資訊" in page_text_after_search:
                    msg = "查無入場照片（可能車號打錯或已離場）"
                    print(f"  -> {msg}，跳過。")
                    update_car_status(car["id"], "pending", msg)
                    manual_alert_list.append(f"{name} ({plate}) - {msg}")
                    continue

                # 安全防呆：檢查是否出現多台同末四碼車輛
                if has_multiple_cars(page):
                    msg = "⚠️ 發現多台同末四碼車輛，請手動確認照片退車"
                    print(f"  -> {msg}")
                    update_car_status(car["id"], "pending", msg)
                    manual_alert_list.append(f"{name} ({plate}) - {msg}")
                    continue

                # ★ 步驟 B（修正重點）：直接點擊包含車牌末四碼或「停車場」字樣的愛車區塊，不再誤點 Logo！
                car_card = page.get_by_text(plate).first
                if car_card.count() == 0:
                    car_card = page.get_by_text("停車場").first

                if car_card.count() == 0:
                    msg = "查無入場照片（可能車號打錯或已離場）"
                    print(f"  -> {msg}，跳過。")
                    update_car_status(car["id"], "pending", msg)
                    manual_alert_list.append(f"{name} ({plate}) - {msg}")
                    continue

                car_card.scroll_into_view_if_needed()
                car_card.click()
                print(f"  -> 已點選愛車區塊 ({plate})")
                page.wait_for_timeout(1200)

                # 步驟 C：點擊「下一步」
                next_btn = page.get_by_role("button", name="下一步")
                next_btn.scroll_into_view_if_needed()
                if not next_btn.is_enabled():
                    msg = "下一步按鈕無法點擊，請手動確認"
                    print(f"  -> {msg}")
                    update_car_status(car["id"], "pending", msg)
                    manual_alert_list.append(f"{name} ({plate}) - {msg}")
                    continue
                next_btn.click()
                print("  -> 已點擊「下一步」")

                # 步驟 D：明確等待「應繳金額」載入完成（最多等 10 秒）
                try:
                    page.get_by_text("應繳金額").wait_for(state="visible", timeout=10000)
                except Exception:
                    print("  -> [除錯] 等待「應繳金額」逾時，目前頁面文字如下：")
                    print(page.inner_text("body")[:300])

                page_text = page.inner_text("body")
                if "0元" not in page_text and "0 元" not in page_text:
                    msg = "⚠️ 未顯示 0 元，已安全攔截，請手動確認"
                    print(f"  -> {msg}")
                    update_car_status(car["id"], "pending", msg)
                    manual_alert_list.append(f"{name} ({plate}) - {msg}")
                    continue

                pay_btn = page.get_by_text("下一步,信用卡扣款")
                pay_btn.scroll_into_view_if_needed()
                pay_btn.click()
                print("  -> 已點擊「下一步,信用卡扣款」")

                # 步驟 E：明確等待「無需繳費」出現（最多等 10 秒）
                try:
                    page.get_by_text("無需繳費").wait_for(state="visible", timeout=10000)
                except Exception:
                    print("  -> [除錯] 等待「無需繳費」逾時，目前最後頁面文字如下：")
                    print(page.inner_text("body")[:300])

                final_text = page.inner_text("body")
                if "無需繳費" in final_text:
                    done_now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))
                    done_time = done_now.strftime("%H:%M")
                    deadline_time = (done_now + datetime.timedelta(minutes=15)).strftime("%H:%M")
                    msg = f"已於 {done_time} 退車（請於 {deadline_time} 前離場）"
                    print(f"  -> 成功！{name} ({plate}) {msg}")
                    update_car_status(car["id"], "done", msg)
                else:
                    msg = "結果未確認，請人工檢查"
                    print(f"  -> {msg}")
                    update_car_status(car["id"], "pending", msg)
                    manual_alert_list.append(f"{name} ({plate}) - {msg}")

            except Exception as e:
                msg = "執行錯誤，請手動確認"
                print(f"  -> 處理 {name} ({plate}) 時發生錯誤：{e}")
                update_car_status(car["id"], "pending", msg)
                manual_alert_list.append(f"{name} ({plate}) - {msg}")

        browser.close()

    print("\n================ 執行總結 ================")
    if manual_alert_list:
        print("以下車輛需要人工確認退車：")
        for item in manual_alert_list:
            print(f"  - {item}")
    else:
        print("所有車輛皆已順利處理完畢！")


if __name__ == "__main__":
    main()
