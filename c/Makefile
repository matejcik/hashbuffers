CC ?= cc
CFLAGS ?= -std=c99 -Wall -Wextra -Werror -O2
SANFLAGS = -std=c99 -Wall -Wextra -Werror -g -fsanitize=address,undefined
SRCS = hashbuf_read.c hashbuf_build.c
HDRS = hashbuf_types.h hashbuf_read.h hashbuf_build.h

.PHONY: all test sanitize clean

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

clean:
	rm -f hashbuf_read.o hashbuf_build.o hashbuf.o test_hashbuf test_hashbuf_san
