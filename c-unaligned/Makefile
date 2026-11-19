CC ?= cc
CFLAGS ?= -std=c99 -Wall -Wextra -Werror -O2
SANFLAGS = -std=c99 -Wall -Wextra -Werror -g -fsanitize=address,undefined
SRCS = hashbuf_read.c hashbuf_build.c
HDRS = hashbuf_types.h hashbuf_read.h hashbuf_build.h

ARM_CC ?= arm-none-eabi-gcc
ARM_CFLAGS ?= -std=c99 -Wall -Wextra -Werror -Os -mcpu=cortex-m33 -mthumb

.PHONY: all test sanitize arm clean

all: hashbuf_read.o hashbuf_build.o

hashbuf_read.o: hashbuf_read.c hashbuf_read.h hashbuf_types.h
	$(CC) $(CFLAGS) -c hashbuf_read.c -o hashbuf_read.o

hashbuf_build.o: hashbuf_build.c hashbuf_build.h hashbuf_types.h
	$(CC) $(CFLAGS) -c hashbuf_build.c -o hashbuf_build.o

test: test_hashbuf
	./test_hashbuf

test_hashbuf: $(SRCS) $(HDRS) test_hashbuf.c
	$(CC) $(CFLAGS) $(SRCS) test_hashbuf.c -o test_hashbuf

sanitize: $(SRCS) $(HDRS) test_hashbuf.c
	$(CC) $(SANFLAGS) $(SRCS) test_hashbuf.c -o test_hashbuf_san
	./test_hashbuf_san

# Cross-compile the reader for the STM32U5 core, for size and codegen checks.
arm: hashbuf_read.c hashbuf_read.h hashbuf_types.h
	$(ARM_CC) $(ARM_CFLAGS) -c hashbuf_read.c -o hashbuf_read.arm.o
	arm-none-eabi-size hashbuf_read.arm.o

clean:
	rm -f *.o test_hashbuf test_hashbuf_san
	rm -rf test_hashbuf_san.dSYM
