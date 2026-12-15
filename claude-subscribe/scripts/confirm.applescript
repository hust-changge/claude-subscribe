on run argv
    try
        set answer to display dialog (item 1 of argv) with title "Claude Pro 订阅助手" buttons {"否", "是"} default button "否" cancel button "否" giving up after 180
        if gave up of answer then return "no"
        if button returned of answer is "是" then return "yes"
    on error number -128
        return "no"
    end try
    return "no"
end run
