CC_WIN64 ?= x86_64-w64-mingw32-gcc
SRC      := bik2mp4/native/bink2dump.c
OUT      := build/bink2dump.exe

.PHONY: build test install clean

build: $(OUT)

$(OUT): $(SRC)
	@mkdir -p build
	$(CC_WIN64) -O2 -Wall -Wextra -o $(OUT) $(SRC)

test:
	python3 -m unittest discover -s tests -v

install:
	pip install -e .

clean:
	rm -rf build dist *.egg-info
	find . -type d -name __pycache__ -exec rm -rf {} +
