import telebot
import requests
from bs4 import BeautifulSoup
import time
import re
from apscheduler.schedulers.background import BackgroundScheduler
from collections import deque

# ==========================================
# НАСТРОЙКИ БОТА
# ==========================================
# 1. Получи токен у @BotFather в Telegram
BOT_TOKEN = "8926297729:AAEJ1TVo9p5tYnGO5GM-WdKplMyM5sq78Us"

# 2. Узнай свой ID через бота @userinfobot (нужно для отправки логов и авто-проверок)
ADMIN_ID = "@DinozaBro"

bot = telebot.TeleBot(BOT_TOKEN)

# Память для антидублей (храним 120 последних ссылок, чтобы не слать повторы)
# Бот без БД, поэтому данные живут в оперативной памяти до перезагрузки.
sent_links_cache = deque(maxlen=120)

# Список исключений (части слов в нижнем регистре для широкого охвата)
EXCLUSIONS = [
    "шланг", "теплиц", "лестниц", "бетономешалк", "качел", "ванн", 
    "двер", "радиатор", "листов", "труб", "кабел", "бухт", "цемент", 
    "плитк", "кирпич", "мешк", "смес", "баллон", "сверл", "бит", 
    "крепеж", "крепёж", "перчатк", "изолент", "спецодежд", "обувь", 
    "мебел", "станок", "станки"
]

def is_excluded(title):
    """Проверяет, содержит ли название товара слова из списка исключений."""
    title_lower = title.lower()
    for word in EXCLUSIONS:
        if word in title_lower:
            return True
    return False

# ==========================================
# ЛОГИКА ПАРСИНГА
# ==========================================
def parse_sales():
    """Собирает товары со страницы акций и фильтрует их."""
    url = "https://www.vseinstrumenti.ru/promotions/"
    
    # Имитируем запрос от обычного браузера, чтобы нас не заблокировали
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8",
    }
    
    # Делаем HTTP-запрос
    response = requests.get(url, headers=headers, timeout=15)
    response.raise_for_status() # Вызовет ошибку, если сайт не ответил 200 OK

    soup = BeautifulSoup(response.text, 'html.parser')
    products = []

    # Ищем все блоки, похожие на карточки товаров
    # Регулярное выражение ищет классы со словом product, card или item
    cards = soup.find_all('div', class_=re.compile(r'product|card|item', re.I))
    
    for card in cards:
        try:
            # 1. Находим ссылку и название
            link_tag = card.find('a', href=re.compile(r'/(product|instrument|item)/'))
            if not link_tag:
                continue
                
            link = link_tag['href']
            if not link.startswith('http'):
                link = "https://www.vseinstrumenti.ru" + link
                
            title = link_tag.get('title') or link_tag.text.strip()
            if not title:
                continue

            # 2. Исключаем габаритные/нежелательные товары
            if is_excluded(title):
                continue

            # 3. Ищем цены (умный поиск по тексту всей карточки)
            # Убираем все пробелы, чтобы "15 000 ₽" превратилось в "15000₽"
            raw_text = card.get_text(separator=" ")
            clean_text = re.sub(r'[\s\xa0]', '', raw_text)

            # Ищем все числа, за которыми сразу идет знак ₽ или слово руб
            prices_str = re.findall(r'(\d+)(?:₽|руб)', clean_text, re.IGNORECASE)
            prices = [int(p) for p in prices_str if int(p) > 0]
            
            if len(prices) < 2:
                continue # Если нет хотя бы 2 цен (старой и новой), это не скидка
                
            new_price = min(prices)
            old_price = max(prices)
            
            # 4. Фильтр цены (от 1500 до 20000 руб)
            if not (1500 <= new_price <= 20000):
                continue
                
            # 5. Считаем скидку
            discount = int(((old_price - new_price) / old_price) * 100)
            
            # 6. Фильтр скидки (строго больше 50%)
            if discount <= 50:
                continue
                
            products.append({
                'title': title,
                'old_price': old_price,
                'new_price': new_price,
                'discount': discount,
                'link': link
            })
        except Exception:
            continue # Если с одной карточкой что-то не так, просто пропускаем её

    # Убираем возможные дубликаты товаров на самой странице
    unique_products = []
    seen = set()
    for p in products:
        if p['link'] not in seen:
            unique_products.append(p)
            seen.add(p['link'])

    # Сортируем по размеру скидки (от большей к меньшей)
    unique_products.sort(key=lambda x: x['discount'], reverse=True)
    return unique_products[:20] # Отдаем только TOP-20

# ==========================================
# ОСНОВНОЙ ПРОЦЕСС (С РЕТРАЯМИ)
# ==========================================
def run_check(chat_id):
    bot.send_message(chat_id, "⏳ Проверяю сайт на наличие скидок...")
    
    products = None
    
    # Обработка ошибок: 1 повторная попытка
    try:
        products = parse_sales()
    except Exception as e:
        print(f"Ошибка парсинга (попытка 1): {e}")
        time.sleep(10) # Пауза перед второй попыткой
        try:
            products = parse_sales()
        except Exception as e2:
            print(f"Ошибка парсинга (попытка 2): {e2}")
            bot.send_message(chat_id, f"❌ Ошибка парсинга 2 раза подряд.\n{e2}")
            return

    # Если товаров 0
    if not products:
        bot.send_message(chat_id, "Сегодня скидок не найдено")
        return

    sent_count = 0
    for p in products:
        # Проверка на антидубль (отправляли ли мы этот товар недавно?)
        if p['link'] in sent_links_cache:
            continue 
            
        message_text = (
            f"Раздел: Акции\n"
            f"{p['title']}\n"
            f"Старая цена: {p['old_price']} ₽\n"
            f"Новая цена: {p['new_price']} ₽\n"
            f"Скидка: {p['discount']}%\n"
            f"{p['link']}"
        )
        
        try:
            bot.send_message(chat_id, message_text, disable_web_page_preview=True)
            sent_links_cache.append(p['link']) # Запоминаем ссылку
            sent_count += 1
            time.sleep(1.5) # Задержка, чтобы Telegram не забанил за спам
        except Exception as e:
            print(f"Ошибка при отправке сообщения: {e}")

    # Если мы нашли товары, но все они оказались дублями
    if sent_count == 0:
        bot.send_message(chat_id, "Новых скидок не найдено (все подходящие товары вы уже видели).")

# ==========================================
# ОБРАБОТЧИКИ КОМАНД TELEGRAM
# ==========================================
@bot.message_handler(commands=['start'])
def cmd_start(message):
    text = (
        "Привет! Я бот для поиска скидок.\n"
        "Я проверяю акции каждый день.\n"
        "Нажми /check для ручного запуска."
    )
    bot.send_message(message.chat.id, text)

@bot.message_handler(commands=['check'])
def cmd_check(message):
    run_check(message.chat.id)

# ==========================================
# ЗАПУСК ПО РАСПИСАНИЮ
# ==========================================
def scheduled_job():
    # Эта функция срабатывает каждый день автоматически
    run_check(ADMIN_ID)

if __name__ == "__main__":
    # Настраиваем планировщик задач
    scheduler = BackgroundScheduler(timezone="Europe/Moscow")
    
    # Задаем время автоматического запуска (например, 10:30 утра)
    scheduler.add_job(scheduled_job, 'cron', hour=10, minute=30)
    scheduler.start()

    print("✅ Бот успешно запущен!")
    # Запускаем бесконечный цикл работы бота
    try:
        bot.polling(none_stop=True)
    except Exception as e:
        print(f"Критическая ошибка: {e}")