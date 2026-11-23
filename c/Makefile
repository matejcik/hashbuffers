CC ?= cc
CFLAGS ?= -std=c99 -Wall -Wextra -Werror -O2
SANFLAGS = -std=c99 -Wall -Wextra -Werror -g -fsanitize=address,undefined
CORE = hashbuf_read.c hashbuf_build.c
SBR = hashbuf_sbr.c
HDRS = hashbuf_types.h hashbuf_read.h hashbuf_build.h hashbuf_sbr.h

ARM_CC ?= arm-none-eabi-gcc
ARM_CFLAGS ?= -std=c99 -Wall -Wextra -Werror -Os -mcpu=cortex-m33 -mthumb

CODEGEN ?= cargo run --quiet --manifest-path ../codegen/Cargo.toml --bin hashbuffers-codegen --

.PHONY: all test sanitize arm clean regen

all: hashbuf_read.o hashbuf_build.o hashbuf_sbr.o

hashbuf_read.o: hashbuf_read.c $(HDRS)
	$(CC) $(CFLAGS) -c hashbuf_read.c -o hashbuf_read.o

hashbuf_build.o: hashbuf_build.c $(HDRS)
	$(CC) $(CFLAGS) -c hashbuf_build.c -o hashbuf_build.o

hashbuf_sbr.o: hashbuf_sbr.c $(HDRS)
	$(CC) $(CFLAGS) -c hashbuf_sbr.c -o hashbuf_sbr.o

test: test_hashbuf test_sbr
	./test_hashbuf
	./test_sbr

test_hashbuf: $(CORE) $(HDRS) test_hashbuf.c
	$(CC) $(CFLAGS) $(CORE) test_hashbuf.c -o test_hashbuf

test_sbr: $(CORE) $(SBR) $(HDRS) test_sbr.c test_sbr_schema.h
	$(CC) $(CFLAGS) $(CORE) $(SBR) test_sbr.c -o test_sbr

sanitize: $(CORE) $(SBR) $(HDRS) test_hashbuf.c test_sbr.c test_sbr_schema.h
	$(CC) $(SANFLAGS) $(CORE) test_hashbuf.c -o test_hashbuf_san
	./test_hashbuf_san
	$(CC) $(SANFLAGS) $(CORE) $(SBR) test_sbr.c -o test_sbr_san
	./test_sbr_san

# Regenerate the checked-in schema header used by test_sbr.c.
regen:
	$(CODEGEN) --emit c-sbr --prefix t_ --out gen test_sbr.kdl
	mv gen/test_sbr.h test_sbr_schema.h
	rmdir gen

# Cross-compile the readers for the STM32U5 core, for size and codegen checks.
arm: hashbuf_read.c hashbuf_sbr.c $(HDRS)
	$(ARM_CC) $(ARM_CFLAGS) -c hashbuf_read.c -o hashbuf_read.arm.o
	$(ARM_CC) $(ARM_CFLAGS) -c hashbuf_sbr.c -o hashbuf_sbr.arm.o
	arm-none-eabi-size hashbuf_read.arm.o hashbuf_sbr.arm.o

clean:
	rm -f *.o test_hashbuf test_hashbuf_san test_sbr test_sbr_san
	rm -rf *.dSYM
