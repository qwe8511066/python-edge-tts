import os
import re
import asyncio
import edge_tts
import subprocess
import tempfile
import shutil
from datetime import datetime

# ================= 配置区 =================
VOICE = "zh-CN-XiaoxiaoNeural"   # 中文语音（可改）
TEXT_FILE = "我家老婆来自一千年前.txt"  # 输入的完整小说文件
CHAPTERS_PER_FILE = 50           # 每个文件包含的章节数
WHETHER_GENERATED_LRC = False    # 是否生成 LRC
MAX_RETRY = 3                    # 单片段最大重试次数
# ==========================================

# ---------- 根据文件名生成输出目录 ----------
base_name = os.path.splitext(os.path.basename(TEXT_FILE))[0]
# 安全处理中文路径和特殊字符
safe_name = re.sub(r'[^\w\u4e00-\u9fff]', '_', base_name)
OUTPUT_DIR = os.path.join(os.getcwd(), "output_txt", safe_name)
os.makedirs(OUTPUT_DIR, exist_ok=True)


# ---------- 中文数字转阿拉伯数字 ----------
def chinese_to_arabic(cn_num):
    cn_nums = {'零': 0, '一': 1, '二': 2, '三': 3, '四': 4, '五': 5, '六': 6, '七': 7, '八': 8, '九': 9}
    cn_units = {'十': 10, '百': 100, '千': 1000, '万': 10000}
    
    result = 0
    temp = 0
    
    for char in cn_num:
        if char in cn_nums:
            temp += cn_nums[char]
        elif char in cn_units:
            if temp == 0 and char == '十':
                temp = 1
            result += temp * cn_units[char]
            temp = 0
        else:
            # 不是中文数字，尝试直接转为整数
            try:
                return int(cn_num)
            except ValueError:
                return 0
    
    result += temp
    return result


# ---------- 按章节分割文本 ----------
def split_text_by_chapter(input_file, output_dir):
    os.makedirs(output_dir, exist_ok=True)
    with open(input_file, "r", encoding="utf-8") as f:
        text = f.read()
    
    # 支持中文数字和阿拉伯数字的章节匹配
    pattern = re.compile(r"(第([一二三四五六七八九十百千万\d]+)章)")
    matches = list(pattern.finditer(text))
    if not matches:
        raise ValueError("❌ 未找到任何章节，请检查文本格式（需包含 '第X章'，X可以是中文数字或阿拉伯数字）")

    files = []
    total_matches = len(matches)

    for i in range(0, total_matches, CHAPTERS_PER_FILE):
        start_idx = i
        end_idx = min(i + CHAPTERS_PER_FILE, total_matches)
        # 处理中文数字或阿拉伯数字
        start_chap_num = matches[start_idx].group(2)
        end_chap_num = matches[end_idx - 1].group(2)
        
        # 尝试直接转换为整数（阿拉伯数字），如果失败则转为中文数字
        try:
            start_chap = int(start_chap_num)
        except ValueError:
            start_chap = chinese_to_arabic(start_chap_num)
        
        try:
            end_chap = int(end_chap_num)
        except ValueError:
            end_chap = chinese_to_arabic(end_chap_num)

        start_pos = matches[start_idx].start()
        end_pos = matches[end_idx].start() if end_idx < total_matches else len(text)
        chunk_text = text[start_pos:end_pos]

        file_name = f"{safe_name}({start_chap}-{end_chap}章).txt"
        out_file = os.path.join(output_dir, file_name)

        with open(out_file, "w", encoding="utf-8") as f:
            f.write(chunk_text)

        files.append(out_file)
        print(f"📘 生成章节文件：{out_file}")
    
    return files


# ---------- 使用 ffmpeg 获取音频时长 ----------
def get_audio_duration(mp3_file):
    """自动兼容中文名和相对路径的安全获取时长函数"""
    ffprobe_path = shutil.which("ffprobe")
    if not ffprobe_path:
        print("⚠️ 未找到 ffprobe，请确认已安装并加入 PATH")
        return 0

    abs_path = os.path.abspath(mp3_file)
    abs_path = abs_path.replace("\\", "/")  # 防止 Windows 路径问题

    # 拷贝到英文临时目录，避免中文路径引发 ffprobe 无输出
    tmp_dir = tempfile.gettempdir()
    tmp_mp3 = os.path.join(tmp_dir, "temp_audio.mp3")
    shutil.copy(abs_path, tmp_mp3)

    try:
        cmd = f'"{ffprobe_path}" -v quiet -show_entries format=duration -of csv=p=0 "{tmp_mp3}"'
        result = subprocess.run(cmd, capture_output=True, text=True, shell=True)
        duration_str = result.stdout.strip()
        if not duration_str:
            print(f"⚠️ ffprobe 无输出，可能音频损坏：{mp3_file}")
            return 0
        return float(duration_str)
    except Exception as e:
        print(f"⚠️ 获取时长失败：{e}")
        return 0
    finally:
        try:
            os.remove(tmp_mp3)
        except:
            pass


# ---------- 生成 LRC ----------
def generate_lrc(mp3_file, txt_file):
    lrc_file = os.path.splitext(mp3_file)[0] + ".lrc"
    duration_sec = get_audio_duration(mp3_file)

    with open(txt_file, "r", encoding="utf-8") as f:
        lines = [line.strip() for line in f if line.strip()]

    if not lines:
        print(f"⚠️ 歌词为空：{txt_file}")
        return

    interval = duration_sec / len(lines)
    lrc_lines = []
    for i, line in enumerate(lines):
        total_sec = interval * i
        minutes = int(total_sec // 60)
        seconds = int(total_sec % 60)
        hundredths = int((total_sec - minutes*60 - seconds) * 100)
        lrc_time = f"[{minutes:02d}:{seconds:02d}.{hundredths:02d}]"
        lrc_lines.append(f"{lrc_time}{line}")

    with open(lrc_file, "w", encoding="utf-8") as f:
        f.write("\n".join(lrc_lines))

    print(f"🎵 已生成 LRC 文件：{lrc_file}")


# ---------- 使用 edge-tts 生成单个 mp3（含重试） ----------
async def synthesize_txt_to_mp3(txt_path, voice=VOICE, max_retry=MAX_RETRY):
    base_name = os.path.splitext(txt_path)[0]
    out_mp3 = base_name + ".mp3"

    if os.path.exists(out_mp3):
        print(f"✅ 已存在，跳过：{out_mp3}")
        if WHETHER_GENERATED_LRC:
            generate_lrc(out_mp3, txt_path)
        return out_mp3

    with open(txt_path, "r", encoding="utf-8") as f:
        text = f.read()

    for attempt in range(1, max_retry + 1):
        try:
            communicate = edge_tts.Communicate(text, voice=voice)
            await communicate.save(out_mp3)
            print(f"🎧 已生成音频：{out_mp3}")
            if WHETHER_GENERATED_LRC:
                generate_lrc(out_mp3, txt_path)
            return out_mp3
        except Exception as e:
            print(f"⚠️ 生成失败 {txt_path} 第 {attempt} 次尝试，错误：{e}")
            await asyncio.sleep(3)

    print(f"❌ {txt_path} 最终失败，请检查网络或稍后重试")
    return None


# ---------- 主程序 ----------
async def main():
    # 记录开始时间
    start_time = datetime.now()
    print(f"⏰ 开始时间：{start_time.strftime('%Y-%m-%d %H:%M:%S')}")
    print("🚀 开始按章节切割文本...")
    
    txt_files = split_text_by_chapter(TEXT_FILE, OUTPUT_DIR)

    print("\n🎙️ 开始语音合成...")
    tasks = [synthesize_txt_to_mp3(txt) for txt in txt_files]
    results = await asyncio.gather(*tasks, return_exceptions=True)

    # 记录失败文件
    failed_files = [txt_files[i] for i, r in enumerate(results) if r is None]
    if failed_files:
        print(f"\n⚠️ 以下文件生成失败，可再次重试：")
        for f in failed_files:
            print("  ", f)
    
    # 记录结束时间
    end_time = datetime.now()
    total_time = end_time - start_time
    
    print("\n✅ 所有可生成的章节已完成！")
    print(f"⏰ 结束时间：{end_time.strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"⏱️ 总耗时：{total_time}（{total_time.total_seconds():.2f} 秒）")
    print("输出目录：", OUTPUT_DIR)
    print("生成的 MP3 文件：")
    for mp3 in results:
        if mp3:
            print("  ", mp3)


if __name__ == "__main__":
    asyncio.run(main())
