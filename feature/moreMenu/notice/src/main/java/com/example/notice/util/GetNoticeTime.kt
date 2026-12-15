package com.example.notice.util

import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.TimeUnit

private const val NOTICE_TIME_PATTERN = "yyyy-MM-dd'T'HH:mm:ss"
private const val MONTH_DAY_PATTERN = "MM월 dd일"

fun String.getNoticeTime(): String {
    val formatter = SimpleDateFormat(NOTICE_TIME_PATTERN, Locale.getDefault())
    val parsedTime = formatter.parse(this)!!
    val diff = Date().time - parsedTime.time

    val hours = TimeUnit.MILLISECONDS.toHours(diff)
    val minutes = TimeUnit.MILLISECONDS.toMinutes(diff)

    return when {
        hours < 1 -> "${minutes}분 전"
        hours < 24 -> "${hours}시간 ${minutes}분 전"
        else -> SimpleDateFormat(MONTH_DAY_PATTERN, Locale.getDefault()).format(parsedTime)
    }
}
