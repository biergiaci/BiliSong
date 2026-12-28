package com.bilisong.mobile;

import android.media.AudioFormat;
import android.media.MediaCodec;
import android.media.MediaExtractor;
import android.media.MediaFormat;

import java.io.BufferedOutputStream;
import java.io.FileOutputStream;
import java.io.RandomAccessFile;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.channels.FileChannel;

/** 用系统 MediaCodec 把 B 站音轨的指定时间窗口解码成 16-bit PCM WAV。 */
public final class AudioDecoder {
    private static final int TIMEOUT_US = 20_000;

    private AudioDecoder() {
    }

    /**
     * 解码压缩音频窗口。成功返回 true；无法处理的格式会抛异常。
     * 输出 WAV 保留解码器原始采样率与声道数，Python 侧再重采样到 8 kHz。
     */
    public static boolean decodeWindow(String inputPath, String outputPath, double startSeconds, double durationSeconds) throws Exception {
        MediaExtractor extractor = new MediaExtractor();
        MediaCodec decoder = null;
        BufferedOutputStream out = null;
        try {
            extractor.setDataSource(inputPath);
            int audioTrack = -1;
            MediaFormat inputFormat = null;
            for (int i = 0; i < extractor.getTrackCount(); i++) {
                MediaFormat format = extractor.getTrackFormat(i);
                String mime = format.getString(MediaFormat.KEY_MIME);
                if (mime != null && mime.startsWith("audio/")) {
                    audioTrack = i;
                    inputFormat = format;
                    break;
                }
            }
            if (audioTrack < 0 || inputFormat == null) {
                throw new IllegalStateException("音频文件里没有可解码的音轨");
            }
            extractor.selectTrack(audioTrack);
            long startUs = Math.max(0L, (long) (startSeconds * 1_000_000.0));
            if (startUs > 0L) {
                extractor.seekTo(startUs, MediaExtractor.SEEK_TO_CLOSEST_SYNC);
            }
            String mime = inputFormat.getString(MediaFormat.KEY_MIME);
            if (mime == null) mime = "audio/mp4a-latm";
            decoder = MediaCodec.createDecoderByType(mime);
            inputFormat.setInteger(MediaFormat.KEY_PCM_ENCODING, AudioFormat.ENCODING_PCM_16BIT);
            decoder.configure(inputFormat, null, null, 0);
            decoder.start();

            out = new BufferedOutputStream(new FileOutputStream(outputPath), 65536);
            out.write(new byte[44], 0, 44);
            long dataBytes = 0L;
            long maxBytes = -1L;
            int outputSampleRate = inputFormat.containsKey(MediaFormat.KEY_SAMPLE_RATE)
                    ? inputFormat.getInteger(MediaFormat.KEY_SAMPLE_RATE) : 44100;
            int outputChannels = inputFormat.containsKey(MediaFormat.KEY_CHANNEL_COUNT)
                    ? inputFormat.getInteger(MediaFormat.KEY_CHANNEL_COUNT) : 2;

            MediaCodec.BufferInfo info = new MediaCodec.BufferInfo();
            boolean inputDone = false;
            boolean outputDone = false;
            boolean outputFormatSeen = false;
            while (!outputDone) {
                if (!inputDone) {
                    int inIndex = decoder.dequeueInputBuffer(TIMEOUT_US);
                    if (inIndex >= 0) {
                        ByteBuffer inputBuffer = decoder.getInputBuffer(inIndex);
                        int sampleSize = extractor.readSampleData(inputBuffer, 0);
                        if (sampleSize < 0) {
                            decoder.queueInputBuffer(inIndex, 0, 0, 0L, MediaCodec.BUFFER_FLAG_END_OF_STREAM);
                            inputDone = true;
                        } else {
                            long pts = extractor.getSampleTime();
                            decoder.queueInputBuffer(inIndex, 0, sampleSize, pts, 0);
                            extractor.advance();
                        }
                    }
                }
                int outIndex = decoder.dequeueOutputBuffer(info, TIMEOUT_US);
                if (outIndex == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) {
                    MediaFormat outFormat = decoder.getOutputFormat();
                    if (outFormat.containsKey(MediaFormat.KEY_SAMPLE_RATE)) {
                        outputSampleRate = outFormat.getInteger(MediaFormat.KEY_SAMPLE_RATE);
                    }
                    if (outFormat.containsKey(MediaFormat.KEY_CHANNEL_COUNT)) {
                        outputChannels = outFormat.getInteger(MediaFormat.KEY_CHANNEL_COUNT);
                    }
                    int bytesPerSample = 2;
                    long durationUs = Math.max(1L, (long) (Math.max(1.0, durationSeconds) * 1_000_000.0));
                    maxBytes = outputSampleRate * bytesPerSample * Math.max(1, outputChannels) * durationUs / 1_000_000L;
                    outputFormatSeen = true;
                } else if (outIndex >= 0) {
                    ByteBuffer outputBuffer = decoder.getOutputBuffer(outIndex);
                    if (outputBuffer != null && info.size > 0) {
                        outputBuffer.position(info.offset);
                        outputBuffer.limit(info.offset + info.size);
                        byte[] bytes = new byte[info.size];
                        outputBuffer.get(bytes);
                        if (maxBytes <= 0L && !outputFormatSeen) {
                            long durationUs = Math.max(1L, (long) (Math.max(1.0, durationSeconds) * 1_000_000.0));
                            maxBytes = outputSampleRate * 2L * Math.max(1, outputChannels) * durationUs / 1_000_000L;
                        }
                        // seekTo(SEEK_TO_CLOSEST_SYNC) 会退到窗口起点之前的关键帧，解码器输出会包含
                        // pts < startUs 的样本；不丢弃的话每个窗口都会提前一个关键帧间隔，时间轴偏早。
                        int srcOffset = 0;
                        if (info.presentationTimeUs < startUs) {
                            long frameBytes = (long) Math.max(1, outputChannels) * 2L;
                            long skipFrames = (long) Math.ceil(
                                    (startUs - info.presentationTimeUs) * (double) Math.max(1, outputSampleRate) / 1_000_000.0);
                            long skipBytes = skipFrames * frameBytes;
                            srcOffset = (int) Math.min(bytes.length, skipBytes);
                        }
                        int writeLen = bytes.length - srcOffset;
                        if (maxBytes > 0L && dataBytes + writeLen > maxBytes) {
                            writeLen = (int) Math.max(0L, maxBytes - dataBytes);
                        }
                        if (writeLen > 0) {
                            out.write(bytes, srcOffset, writeLen);
                            dataBytes += writeLen;
                        }
                    }
                    decoder.releaseOutputBuffer(outIndex, false);
                    if ((info.flags & MediaCodec.BUFFER_FLAG_END_OF_STREAM) != 0) {
                        outputDone = true;
                    }
                }
                if (maxBytes > 0L && dataBytes >= maxBytes) {
                    outputDone = true;
                }
            }
            out.close();
            out = null;
            writeWavHeader(outputPath, dataBytes, outputSampleRate, outputChannels);
            return dataBytes > 0L;
        } finally {
            if (out != null) {
                try {
                    out.close();
                } catch (Exception ignored) {
                }
            }
            if (decoder != null) {
                try {
                    decoder.stop();
                } catch (Exception ignored) {
                }
                decoder.release();
            }
            extractor.release();
        }
    }

    private static void writeWavHeader(String path, long dataBytes, int sampleRate, int channels) throws Exception {
        RandomAccessFile raf = new RandomAccessFile(path, "rw");
        try {
            ByteBuffer header = ByteBuffer.allocate(44).order(ByteOrder.LITTLE_ENDIAN);
            header.put("RIFF".getBytes("US-ASCII"));
            header.putInt((int) Math.min(0xFFFFFFFFL, 36L + dataBytes));
            header.put("WAVE".getBytes("US-ASCII"));
            header.put("fmt ".getBytes("US-ASCII"));
            header.putInt(16);
            header.putShort((short) 1);
            header.putShort((short) Math.max(1, channels));
            header.putInt(sampleRate);
            header.putInt(sampleRate * Math.max(1, channels) * 2);
            header.putShort((short) (Math.max(1, channels) * 2));
            header.putShort((short) 16);
            header.put("data".getBytes("US-ASCII"));
            header.putInt((int) Math.min(0xFFFFFFFFL, dataBytes));
            raf.seek(0);
            raf.write(header.array());
        } finally {
            raf.close();
        }
    }
}
