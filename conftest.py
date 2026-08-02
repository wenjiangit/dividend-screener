# conftest.py — 确保测试运行时 src 包在 import path 中
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
